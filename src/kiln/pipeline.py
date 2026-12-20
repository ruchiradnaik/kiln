"""The orchestrator: turns a decision into a task and runs the stages. triage -> gate -> plan -> claim -> worktree -> implement ->
checks -> blind review -> (rework, capped) -> draft PR + merge brief -> a person merges. Every stage is audited, every failure path ends
in an escalation with reasons, and nothing here can merge: `record_merge` only accepts a human who already did it on GitHub."""

from __future__ import annotations

import json
import re
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from . import checks, merge_brief, review, triage
from .actors import FACTORY, Actor, from_login, require_human
from .agents import AgentRunner
from .audit import AuditLog
from .claims import ClaimConflict, ClaimTable
from .config import Config
from .gate import Decision, Gate, combine
from .tasks import State, Task, TaskStore
from .triggers import Trigger, may_trigger, twin_may_start
from .worktrees import Worktrees

SKILLS = Path(__file__).resolve().parent / "skills"
READ_ONLY = ("Read", "Grep", "Glob")
# Build sessions may run the tests (the `verify` skill asks for evidence), and nothing else on the command line: Claude Code permission
# rules scope Bash to pytest. A live run found the implementer BLOCKED without this. The sandbox has no network and no secrets either way.
TESTS = ("Bash(python3 -m pytest:*)", "Bash(python -m pytest:*)", "Bash(pytest:*)")
EDIT = ("Read", "Grep", "Glob", "Edit", "Write", *TESTS)


class Notifier(Protocol):
    def post(self, task: Task, text: str) -> None:
        """Post in the task's chat thread, as Kiln (never as a person)."""


class Publisher(Protocol):
    def open_draft_pr(self, task: Task, title: str, body: str) -> str:
        """Push the task branch and open a DRAFT PR; return its URL. Never merged."""

    def push(self, task: Task, message: str) -> None:
        """Commit the worktree (if anything changed) and push it to the open PR's branch."""

    def post_review(self, task: Task, rev: review.Review, round_no: int) -> None:
        """The reviewer's findings as a PR review comment, posted by the bot identity and marked as the reviewer's (T9)."""

    def unresolved(self, task: Task) -> list[str]:
        """What people still want changed on the PR: unresolved review threads and "changes requested" reviews by humans."""

    def mark_ready(self, task: Task) -> None:
        """Draft -> ready for review. A clean review does only this: a person merges (T1)."""


@dataclass
class Deps:
    cfg: Config
    store: TaskStore
    audit: AuditLog
    claims: ClaimTable
    worktrees: Worktrees
    agents: Callable[[str], AgentRunner]  # role -> a fresh runner: triage | plan | implement | review
    notify: Notifier
    publisher: Publisher
    run: Callable[[list[str], str], tuple[int, str]]  # (argv, cwd) -> (returncode, output): the repo's own commands
    evidence: Callable[[Task], str] = lambda t: t.title
    conventions: Callable[[list[str]], str] = lambda files: ""


def _skill(name: str) -> str:
    return (SKILLS / name / "SKILL.md").read_text()


def stage_skills(role: str, kind: str = "", source: str = "", key: str = "") -> str:
    """The skills one stage runs under. Every build session also gets `verify`; a bug gets `debug` (root cause before any fix); an
    incident from the log watcher also gets `incident` (a fix a person reviews, never a hotfix)."""
    names = {"implement": ["implement", "verify"], "rework": ["rework", "verify"]}.get(role, [role])
    if kind == "bug" and role in ("implement", "rework"):
        names.insert(1, "debug")
    if source == "incident" and role in ("triage", "implement", "rework"):
        names.insert(1, "incident")
    if source == "schedule" and role in (
        "implement",
        "rework",
    ):  # the weekly retro writes conventions; every other schedule is upkeep
        names.insert(1, "retro" if key.startswith("schedule:retro") else "maintain")
    return "\n\n".join(_skill(n) for n in names)


STOP_STATUS = re.compile(r"^STATUS:\s*(NEEDS_CONTEXT|BLOCKED)\b", re.M)
SPEC_APPROVED = "APPROVED SPEC:"  # added to the request when a person approves a spec in chat
SUBTASK = "SUBTASK:"  # starts the request of a task split off an approved spec (never split twice)
MAX_SUBTASKS = 5


class _Audited:
    """Wraps a runner so every call is a fresh session id, written to the audit log with its cost, whoever calls it."""

    def __init__(self, agent: AgentRunner, audit: AuditLog, task_id: str, role: str):
        self.agent, self.audit, self.task_id, self.role = agent, audit, task_id, role

    def run(self, prompt, *, allowed_tools, timeout_s, max_cost_usd, cwd, **extra):
        session = uuid.uuid4().hex[:8]
        self.audit.append(
            "agent.start", self.task_id, FACTORY, role=self.role, session=session, cwd=cwd, tools=list(allowed_tools)
        )
        before = len(getattr(self.agent, "sessions", []))
        try:
            return self.agent.run(
                prompt, allowed_tools=allowed_tools, timeout_s=timeout_s, max_cost_usd=max_cost_usd, cwd=cwd, **extra
            )
        finally:
            spent = sum(x.get("cost_usd", 0) for x in getattr(self.agent, "sessions", [])[before:])
            self.audit.append("agent.end", self.task_id, FACTORY, cost_usd=spent, role=self.role, session=session)


class Pipeline:
    def __init__(self, d: Deps):
        self.d, self.gate = d, Gate(d.cfg.extra_protected)

    # ---- helpers
    def _agent(self, task: Task, role: str) -> AgentRunner:
        return _Audited(self.d.agents(role), self.d.audit, task.id, role)

    def _call(self, task: Task, role: str, prompt: str, tools: tuple[str, ...], cwd: str, cost: float = 1.0) -> str:
        return self._agent(task, role).run(prompt, allowed_tools=tools, timeout_s=1800, max_cost_usd=cost, cwd=cwd)

    def _escalate(self, task: Task, reasons: list[str], ask: bool = False) -> Task:
        """`ask`: a person's answer in the thread can resume this (questions, a spec). Hard stops never set it."""
        self.d.store.escalate(task, reasons, FACTORY, awaiting="answer" if ask else "")
        self.d.claims.release(task.id)
        who = f"{task.trigger['actor']} (this twin's person)" if task.trigger.get("source") == "twin" else "a person"
        self.d.notify.post(
            task, f"Needs {who}: " + "; ".join(reasons)
        )  # T6: a twin's infra, design or contract change waits for its person
        return task

    # ---- entry
    def start(self, trigger: Trigger) -> Task | None:
        refused = (trigger.source == "chat" and not may_trigger(trigger.actor, self.d.cfg)) or (
            trigger.source == "twin" and not twin_may_start(trigger.actor, self.d.cfg)
        )
        if refused:
            self.d.audit.append("trigger.refused", "-", trigger.actor, key=trigger.key)
            return None
        task, created = self.d.store.create(trigger, trigger.text.strip().splitlines()[0] if trigger.text.strip() else "(empty)")
        if not created:
            self.d.notify.post(task, f"Already on it ({task.state.value}).")
            return task
        return self.run(task, trigger.text)

    def run(self, task: Task, text: str) -> Task:
        d, cfg = self.d, self.d.cfg
        if note := d.worktrees.sync(cfg.base_branch):  # triage and the branch must see the code as it is on origin
            d.audit.append("base.stale", task.id, FACTORY, base=cfg.base_branch, why=note)
        try:
            verdict = triage.triage(
                self._agent(task, "triage"), text, str(cfg.repo), skill=stage_skills("triage", source=task.trigger["source"])
            )
        except Exception as exc:  # noqa: BLE001 - an unreadable verdict, a timeout, a crash: all fail closed
            return self._escalate(task, [f"triage failed: {type(exc).__name__}: {str(exc)[:200]}"])
        d.audit.append("triage.verdict", task.id, FACTORY, **verdict.__dict__)
        pre = self.gate.evaluate(list(verdict.affected_paths), "", verdict.kind)
        reasons = triage.reasons_to_escalate(verdict, cfg.triage_min_confidence) + list(pre.reasons)
        if reasons:
            return self._escalate(task, reasons)

        if (
            verdict.kind == "feature"
        ):  # a feature request is the one most likely to be ambiguous: ask before planning, never guess
            asked = self._call(
                task, "clarify", f"{_skill('clarify')}\n\n{triage.wrap_untrusted(text)}", READ_ONLY, str(cfg.repo), 0.5
            )
            if not asked.strip().lower().startswith("none"):
                return self._escalate(task, ["questions before building", asked.strip()[:1200]], ask=True)
            if SPEC_APPROVED not in text and len(verdict.affected_paths) >= cfg.spec_min_paths:  # a project, not a change
                spec = self._call(
                    task, "spec", f"{_skill('spec')}\n\n{triage.wrap_untrusted(text)}", READ_ONLY, str(cfg.repo), 0.5
                )
                return self._escalate(task, ["spec for approval", spec.strip()[:3000]], ask=True)
            if SPEC_APPROVED in text and not text.startswith(SUBTASK) and (parts := self._decompose(task, text)):
                return self._run_subtasks(task, text, parts)

        plan = self._call(task, "plan", f"{_skill('plan')}\n\n{triage.wrap_untrusted(text)}", READ_ONLY, str(cfg.repo), 0.5)
        d.store.transition(task, State.PLANNED, FACTORY)
        d.notify.post(task, f"Plan:\n{plan[:1500]}")

        try:
            d.claims.claim(task.id, list(verdict.affected_paths) or ["*"])
        except ClaimConflict as exc:
            task.parked = {"text": text, "plan": plan, "kind": verdict.kind, "paths": list(verdict.affected_paths)}
            d.store.save(task)
            d.notify.post(task, f"Waiting: {exc}. I will not edit the same files as another task.")
            return task  # stays planned; `resume_parked` builds it once the other task lets go of the files
        return self.build(task, text, plan, verdict.kind, pre)

    def resume_parked(self, task: Task) -> Task:
        """A planned task that waited for another task's files: build it now if they are free, from the plan it already has."""
        p = task.parked
        try:
            self.d.claims.claim(task.id, p["paths"] or ["*"])
        except ClaimConflict:
            return task  # still taken: try again on the next tick, without telling chat again
        task.parked = {}
        self.d.store.save(task)
        if note := self.d.worktrees.sync(self.d.cfg.base_branch):  # the other task may have just been merged: branch from that
            self.d.audit.append("base.stale", task.id, FACTORY, base=self.d.cfg.base_branch, why=note)
        self.d.notify.post(task, "The files are free now. Building.")
        return self.build(task, p["text"], p["plan"], p["kind"], self.gate.evaluate(p["paths"], "", p["kind"]))

    # ---- decompose: an approved spec becomes independent tasks, each with its own worktree, claim and PR
    def _decompose(self, task: Task, text: str) -> list[dict] | None:
        """Independent subtasks, or None (build it as one task). Independence is checked here, not trusted: any shared path means no split."""
        out = self._call(
            task, "decompose", f"{_skill('decompose')}\n\n{triage.wrap_untrusted(text)}", READ_ONLY, str(self.d.cfg.repo), 0.5
        )
        m = re.search(r"\{.*\}", out, re.S)
        try:
            parts = json.loads(m.group(0))["tasks"] if m else []
            ok = isinstance(parts, list) and 2 <= len(parts) <= MAX_SUBTASKS
            ok = ok and all(
                isinstance(x, dict) and str(x.get("request", "")).strip() and isinstance(x.get("paths"), list) for x in parts
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        if not ok:
            return None
        seen: set[str] = set()
        for x in parts:
            paths = {str(q) for q in x["paths"]}
            if not paths or paths & seen:
                return None
            seen |= paths
        return parts

    def _run_subtasks(self, task: Task, text: str, parts: list[dict]) -> Task:
        d = self.d
        spec = text.split(SPEC_APPROVED, 1)[1].strip()
        d.store.transition(task, State.CLOSED, FACTORY, split=len(parts))
        d.notify.post(
            task,
            f"Split into {len(parts)} independent tasks: " + "; ".join(str(x.get("title", x["request"]))[:80] for x in parts),
        )
        for i, x in enumerate(parts, 1):
            req = f"{SUBTASK} {str(x['request']).strip()}\n\n{SPEC_APPROVED}\n{spec}"
            self.start(
                Trigger(
                    "twin" if task.trigger["source"] == "twin" else "chat",
                    f"{task.trigger['key']}#{i}",
                    req,
                    Actor("twin", task.trigger["actor"])
                    if task.trigger["source"] == "twin"
                    else from_login(task.trigger["actor"]),
                    task.trigger["thread"],
                    task.repo,
                )
            )
        return task

    # ---- implement / check / review / rework
    def build(self, task: Task, text: str, plan: str, kind: str, pre, feedback: str = "") -> Task:
        """Implement, check, review, rework. Once the reviewer asks for changes, the draft PR opens and every round is on it: the
        findings as a review comment, the fix as commits, the next review after them (PLAN_TWIN.md phase 3)."""
        d, cfg = self.d, self.d.cfg
        if not task.worktree:  # a person's "changes requested" reuses the PR's worktree
            wt, task.branch = d.worktrees.create(task.id, cfg.base_branch)
            task.worktree = str(wt)
            d.store.transition(task, State.CLAIMED, FACTORY, branch=task.branch)
        last_review, owed = None, []
        while True:
            role = "rework" if feedback else "implement"
            prompt = f"{stage_skills(role, kind, task.trigger['source'], task.trigger['key'])}\n\n## Task\n{triage.wrap_untrusted(text)}\n\n## Plan\n{plan}\n\n## Feedback to answer\n{feedback or '(none)'}"
            out = self._call(task, role, prompt, EDIT, task.worktree, 3.0)
            if role == "implement" and (
                stop := STOP_STATUS.search(out)
            ):  # the session stopped instead of guessing: a person answers
                return self._escalate(
                    task, [f"the implementer reported {stop.group(1)}", out.strip()[-600:]], ask=stop.group(1) == "NEEDS_CONTEXT"
                )
            answers = self._answers(out) if role == "rework" else []
            if owed and answers and all(isinstance(a, dict) and a.get("action") == "disputed" for a in answers):
                reasons = [str(a.get("reason", ""))[:200] for a in answers]
                return self._escalate(task, ["the implementer disputes every blocking finding; a person decides", *reasons])
            files, diff = d.worktrees.files(task.id, cfg.base_branch), d.worktrees.diff(task.id, cfg.base_branch)
            d.store.transition(task, State.IN_REVIEW, FACTORY)
            post = combine(pre, self.gate.evaluate(files, diff, kind))
            if post.escalate:  # the real diff touched something a person decides, whatever triage said
                return self._escalate(task, list(post.reasons))
            found = checks.run_all(files, diff, cfg.scope, cfg.external_checks, task.worktree, d.run)
            parsed = checks.parse_diff(diff)
            new_tests = [  # a new test file, or an existing one that only gained tests (the plan skill allows both; tampering checks the rest)
                p for p, f in parsed.items()
                if checks.TEST_FILE.search(p) and not checks.NOT_SOURCE.search(p)
                and (f["new"] or (not f["removed"] and any(checks.TEST_DEF.search(a) for a in f["added"])))
            ]  # fmt: skip
            if kind == "bug" and cfg.test_command:
                found.append(
                    checks.red_to_green(
                        new_tests,
                        list(cfg.test_command),
                        task.worktree,
                        d.run,
                        lambda _cwd, tests=new_tests: d.worktrees.base_with(task.id, cfg.base_branch, tests),
                    )
                )
            problems = [f"{f.check}: {f.detail}" for f in checks.failures(found)]
            if not problems and owed and (bad := review.validate_rework(owed, answers)):
                problems = [f"rework protocol: {b}" for b in bad]  # unanswered findings: another round, not a pass
            last_review = None
            if not problems and task.pr_url:
                d.publisher.push(task, f"Rework round {task.rework_rounds}")
            if not problems:
                try:
                    last_review = review.review(
                        self._agent(task, "review"), diff, d.evidence(task), d.conventions(files), task.worktree
                    )
                except Exception as exc:  # noqa: BLE001 - no review is never a pass: fail closed, to a person
                    return self._escalate(task, [f"the blind review failed: {type(exc).__name__}: {str(exc)[:200]}"])
                d.audit.append(
                    "review.result",
                    task.id,
                    FACTORY,
                    verdict=last_review.verdict,
                    findings=[f.__dict__ for f in last_review.findings],
                )
                if last_review.verdict == "escalate":
                    return self._escalate(task, ["the reviewer asked for a person"])
                owed = last_review.blocking
                problems = [f"{f.id} [{f.severity}] {f.file}: {f.summary}" for f in owed]
                if owed and not self._on_pr(task, post, diff, last_review):
                    return task
            if not problems:
                break
            if task.rework_rounds >= cfg.max_rework_rounds:
                return self._escalate(task, [f"rework cap ({cfg.max_rework_rounds}) reached", *problems[:5]])
            feedback = "\n".join(problems) + "\nAnswer each blocking finding with a failing test plus a fix, or a reason."
            d.store.transition(task, State.CLAIMED, FACTORY, problems=problems)  # same worktree, next round
        return self._publish(task, post, diff, last_review)

    @staticmethod
    def _answers(text: str) -> list:
        m = re.search(r"\{.*\}", text, re.S)
        try:
            a = json.loads(m.group(0)).get("answers", []) if m else []
        except (ValueError, AttributeError):
            return []
        return a if isinstance(a, list) else []

    def _open(self, task: Task, decision, diff: str, summary: str) -> bool:
        d = self.d
        body = merge_brief.render(task.title, decision, diff, summary, task.rework_rounds, "(url below)")
        try:
            task.pr_url = d.publisher.open_draft_pr(task, task.title, body)
        except Exception as exc:  # noqa: BLE001 - no PR means nothing for a person to review: say so
            self._escalate(task, [f"could not open the draft PR: {type(exc).__name__}: {str(exc)[:200]}"])
            return False
        task.pr_opened = d.store._clock()
        d.store.save(task)
        d.audit.append("pr.opened", task.id, FACTORY, url=task.pr_url, draft=True)
        return True

    def _on_pr(self, task: Task, decision, diff: str, rev: review.Review) -> bool:
        """A review that asks for changes goes on the PR (opened now if it is not yet), and the round is told in chat."""
        d = self.d
        if not task.pr_url:
            if not self._open(task, decision, diff, "Blind review asked for changes; the rounds are on this PR."):
                return False
            d.notify.post(task, f"Draft PR opened: {task.pr_url}")
        try:
            d.publisher.post_review(task, rev, task.rework_rounds + 1)
        except Exception as exc:  # noqa: BLE001 - the rework still has the findings; the PR just misses the comment
            d.audit.append("review.post_failed", task.id, FACTORY, error=f"{type(exc).__name__}: {str(exc)[:200]}")
        d.notify.post(
            task, f"Review round {task.rework_rounds + 1}: {len(rev.blocking)} blocking finding(s), on the PR. Reworking."
        )
        return True

    def _publish(self, task: Task, decision, diff: str, rev: review.Review) -> Task:
        d = self.d
        summary = f"Blind review: {rev.verdict}, {len(rev.findings)} finding(s), none blocking."
        if task.pr_url:
            d.publisher.push(task, "Rework")
            d.publisher.post_review(task, rev, task.rework_rounds + 1)
            d.publisher.mark_ready(task)  # a clean review only marks it ready: a person merges (T1)
            d.audit.append("pr.ready", task.id, FACTORY, url=task.pr_url)
        elif not self._open(task, decision, diff, summary):
            return task
        d.notify.post(task, merge_brief.render(task.title, decision, diff, summary, task.rework_rounds, task.pr_url))
        return task

    def on_changes_requested(self, task_id: str) -> Task:
        """A person asked for changes on the PR: one more rework round from the PR's unresolved comments, in the same worktree, under
        the same cap. A task whose worktree is gone goes to a person instead."""
        d = self.d
        t = d.store.get(task_id)
        if not t.worktree or not Path(t.worktree).exists():
            return self._escalate(t, ["a person asked for changes, and the task's worktree is gone"])
        if t.rework_rounds >= d.cfg.max_rework_rounds:
            return self._escalate(t, [f"a person asked for changes after the rework cap ({d.cfg.max_rework_rounds})"])
        asks = d.publisher.unresolved(t)
        d.notify.post(t, f"Changes requested on the PR; reworking ({len(asks)} comment(s)).")
        d.store.transition(t, State.CLAIMED, FACTORY, reason="changes requested")
        feedback = "\n".join(asks) + "\nAnswer each comment with a failing test plus a fix, or a reason."
        return self.build(t, t.request, "(follow the PR comments)", "feature", Decision(False), feedback)

    # ---- direct chat: a person talks with Claude Code in a worktree; review and safety run when they ask for a PR
    def open_chat(self, trigger: Trigger) -> Task | None:
        """The task (and worktree) a chat conversation works in; None for someone who may not start work."""
        if not may_trigger(trigger.actor, self.d.cfg):
            self.d.audit.append("trigger.refused", "-", trigger.actor, key=trigger.key)
            return None
        task, created = self.d.store.create(trigger, trigger.text.strip().splitlines()[0][:120] or "(chat)")
        if created:
            self.d.store.transition(task, State.PLANNED, FACTORY, chat=True)
            wt, task.branch = self.d.worktrees.create(task.id, self.d.cfg.base_branch)
            task.worktree = str(wt)
            self.d.store.transition(task, State.CLAIMED, FACTORY, branch=task.branch)
        return task

    def chat(self, task: Task, prompt: str, resume: str = "", on_step=None, uploads=None) -> tuple[str, str]:
        """(reply, session id). Sessions live in the state dir per task, so `resume` continues the conversation's Claude Code session.
        `on_step` gets each step Claude Code takes as it takes it, for a chat that shows them live."""
        agent = self.d.agents("chat")
        out = _Audited(agent, self.d.audit, task.id, "chat").run(
            prompt, allowed_tools=(*EDIT, "Skill"), timeout_s=1800, max_cost_usd=2.0, cwd=task.worktree,  # Skill: sandbox/runner.py
            sessions=self.d.cfg.state_dir / "sessions" / task.id, resume=resume,
            **({"on_step": on_step} if on_step else {}), **({"uploads": uploads} if uploads else {}),
        )  # fmt: skip
        return out, getattr(agent, "session_id", "")

    def ship(self, task: Task, title: str) -> Task:
        """The same gate, checks and blind review as a pipeline build; blocking findings go back to the chat, not into a loop."""
        d, cfg = self.d, self.d.cfg
        files, diff = d.worktrees.files(task.id, cfg.base_branch), d.worktrees.diff(task.id, cfg.base_branch)
        if not files:
            d.notify.post(task, "Nothing has changed yet, so there is nothing to open a PR for.")
            return task
        task.title = title.strip()[:120] or task.title
        d.store.transition(task, State.IN_REVIEW, FACTORY)
        decision = self.gate.evaluate(files, diff, "feature")
        if decision.escalate:
            return self._escalate(task, list(decision.reasons))
        problems = [
            f"{f.check}: {f.detail}"
            for f in checks.failures(checks.run_all(files, diff, cfg.scope, cfg.external_checks, task.worktree, d.run))
        ]
        rev = None
        if not problems:
            rev = review.review(self._agent(task, "review"), diff, d.evidence(task), d.conventions(files), task.worktree)
            d.audit.append("review.result", task.id, FACTORY, verdict=rev.verdict, findings=[f.__dict__ for f in rev.findings])
            if rev.verdict == "escalate":
                return self._escalate(task, ["the reviewer asked for a person"])
            problems = [f"{f.id} [{f.severity}] {f.file}: {f.summary}" for f in rev.blocking]
        if problems:
            d.store.transition(task, State.CLAIMED, FACTORY, problems=problems)
            d.notify.post(task, "Not ready for a PR yet:\n" + "\n".join(f"- {p}" for p in problems[:8]))
            return task
        return self._publish(task, decision, diff, rev)

    # ---- after the PR is open
    def on_ci(self, task_id: str, passed: bool) -> Task:
        t = self.d.store.get(task_id)
        if passed and t.state is State.IN_REVIEW:
            self.d.store.transition(t, State.READY, FACTORY)
            try:
                self.d.publisher.mark_ready(t)  # out of draft, or GitHub refuses the person's merge
                self.d.audit.append("pr.ready", t.id, FACTORY, url=t.pr_url)
            except Exception as exc:  # noqa: BLE001 - the person can still click "Ready for review" themselves
                self.d.audit.append("pr.ready_failed", t.id, FACTORY, error=f"{type(exc).__name__}: {str(exc)[:200]}")
            self.d.notify.post(t, f"CI and review passed. Ready for a person to merge: {t.pr_url}")
        elif not passed:
            self.d.notify.post(t, "CI failed; not ready.")
        return t

    def record_merge(self, task_id: str, actor: Actor) -> Task:
        """A person merged on GitHub; record it. A bot or a twin is refused, so it cannot be the merger of record."""
        require_human(actor, "merging")
        t = self.d.store.get(task_id)
        self.d.store.transition(t, State.MERGED, actor)
        self.d.notify.post(t, f"Merged by {actor.id}: {t.pr_url}")
        self.d.claims.release(t.id)
        self.d.worktrees.remove(t.id)
        shutil.rmtree(self.d.cfg.state_dir / "sessions" / t.id, ignore_errors=True)  # a chat task's Claude Code sessions
        return t
