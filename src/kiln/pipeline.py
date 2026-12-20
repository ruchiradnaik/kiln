"""The orchestrator, kept small: one Claude Code session works the request end to end with the kiln skills (triage, plan, implement,
verify), and Kiln runs what must not rest on a skill: the gate on the real diff, the checks, the blind Codex review, rework capped at
N rounds, and a draft PR a person merges. Every step is audited, every failure path ends in an escalation with reasons, and nothing
here can merge: `record_merge` only accepts a human who already did it on GitHub."""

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
from .agents import AgentError, AgentRunner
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
    f = SKILLS / name / "SKILL.md"
    return (f if f.is_file() else SKILLS.parent / "codex_skills" / name / "SKILL.md").read_text()  # the review skill is Codex's


def stage_names(role: str, kind: str = "", source: str = "", key: str = "") -> list[str]:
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
    return names


def stage_skills(role: str, kind: str = "", source: str = "", key: str = "") -> str:
    return "\n\n".join(_skill(n) for n in stage_names(role, kind, source, key))


STOP_STATUS = re.compile(r"^STATUS:\s*(NEEDS_CONTEXT|BLOCKED|ESCALATE|SPLIT)\b", re.M)
SPEC = re.compile(r"^SPEC:[ \t]*\n?(.*?)(?=^(?:SUMMARY|KIND|STATUS):|\Z)", re.M | re.S)  # a design for a person to approve
SUMMARY = re.compile(r"^SUMMARY:[ \t]*\n?(.*?)(?=^(?:KIND|STATUS):|\Z)", re.M | re.S)
SUBTASK = "SUBTASK:"  # starts the request of a task split off an approved spec (never split twice)
MAX_SUBTASKS = 5
# Controlled compaction: a session past this many tokens of context is compacted, keeping what the task cannot lose, before it goes on.
COMPACT_AT = 150_000
COMPACT = (
    "/compact Keep the requirements, every decision and its reason, the files changed and the evidence, the review findings and "
    "how each was answered, and everything still open. Drop file contents and tool output that can be read again."
)
KIND = re.compile(
    r"^KIND:\s*(bug|feature|chore)\b", re.M
)  # what the work session says it built: a bug gets the red-to-green check
SPEC_APPROVED = "APPROVED SPEC:"  # added to the request when a person approves a spec in chat


class _Audited:
    """Wraps a runner so every call is written to the audit log with its cost, whoever calls it. With `task` and a runner that resumes
    (the host runtime), every stage of the task continues the task's one Claude Code session; otherwise each call is a fresh one."""

    def __init__(self, agent: AgentRunner, audit: AuditLog, task_id: str, role: str, task: Task | None = None):
        self.agent, self.audit, self.task_id, self.role = agent, audit, task_id, role
        self.task = task if task is not None and getattr(agent, "resumes", False) and role != "review" else None

    def run(self, prompt, *, allowed_tools, timeout_s, max_cost_usd, cwd, **extra):
        if self.task is not None:
            if self.task.session and Path(cwd).resolve() != Path(self.task.worktree or "/nonexistent").resolve():
                raise AgentError(f"session {self.task.session[:8]} belongs to {self.task.worktree}, not {cwd}")  # rule 11
            extra.setdefault("resume", self.task.session)
            if self.task.session and self.task.context > COMPACT_AT:  # before the stage, not after: the next turn starts lean
                self._run(COMPACT, (), 300, 1.0, cwd, {"resume": self.task.session})
                self.audit.append("session.compacted", self.task_id, FACTORY, before=self.task.context)
                self.task.context = 0
            try:
                return self._run(prompt, allowed_tools, timeout_s, max_cost_usd, cwd, extra)
            finally:
                self.task.session = getattr(self.agent, "session_id", "") or self.task.session
                if spent := getattr(self.agent, "sessions", []):
                    self.task.context = int(spent[-1].get("context", 0)) or self.task.context
        return self._run(prompt, allowed_tools, timeout_s, max_cost_usd, cwd, extra)

    def _run(self, prompt, allowed_tools, timeout_s, max_cost_usd, cwd, extra):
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
        return _Audited(self.d.agents(role), self.d.audit, task.id, role, task)

    def _skills(self, role: str, *names: str) -> str:
        """The stage's skills for the prompt: a pointer to the kiln plugin when the runner loads it (host), else their text."""
        if getattr(self.d.agents(role), "resumes", False):
            from .hostagent import skill_ref

            return skill_ref(*names)
        return "\n\n".join(_skill(n) for n in names)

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
    def start(self, trigger: Trigger, feature: str = "") -> Task | None:
        """`feature`: the feature a split-off task belongs to; a new request starts a feature of its own."""
        refused = (trigger.source == "chat" and not may_trigger(trigger.actor, self.d.cfg)) or (
            trigger.source == "twin" and not twin_may_start(trigger.actor, self.d.cfg)
        )
        if refused:
            self.d.audit.append("trigger.refused", "-", trigger.actor, key=trigger.key)
            return None
        title = trigger.text.strip().splitlines()[0] if trigger.text.strip() else "(empty)"
        task, created = self.d.store.create(trigger, title, feature)
        if not created:
            self.d.notify.post(task, f"Already on it ({task.state.value}).")
            return task
        return self.run(task, trigger.text)

    def run(self, task: Task, text: str) -> Task:
        """One Claude Code session takes the request from triage to a verified change, guided by the kiln skills (`kiln:work`); Kiln
        then runs what must not rest on a skill: the gate on the real diff, the checks, the blind Codex review, the cap and the PR."""
        d, cfg = self.d, self.d.cfg
        if note := d.worktrees.sync(cfg.base_branch):  # the branch must start from the code as it is on origin
            d.audit.append("base.stale", task.id, FACTORY, base=cfg.base_branch, why=note)
        d.store.transition(task, State.PLANNED, FACTORY)
        return self.build(task, text, "", "", Decision(False))

    def recover(self, task: Task) -> Task:
        """A task Kiln stopped working on mid-way (it was still `running` at start-up). It continues only in its own session and its own
        worktree; a task that never started starts again fresh; anything else goes to a person rather than to a guess (rule 11)."""
        d = self.d
        d.audit.append("task.interrupted", task.id, FACTORY, state=task.state.value, session=task.session[:8])
        task.running = False
        d.store.save(task)
        if task.state is State.READY:
            return task  # its PR was done; nothing was in flight
        if task.state is State.PLANNED and not task.worktree:
            return self.build(task, task.request, "", "", Decision(False))  # no session yet: a fresh start is the same execution
        wt = d.worktrees.path(task.id)
        if not (task.session and task.worktree and Path(task.worktree).resolve() == wt.resolve() and wt.is_dir()):
            return self._escalate(
                task, ["Kiln stopped mid-task and cannot resume it safely (its session or worktree is missing)"]
            )
        if task.state is State.IN_REVIEW:
            d.store.transition(task, State.CLAIMED, FACTORY, reason="recovered")
        d.notify.post(task, "Kiln restarted; continuing this task in its own session.")
        note = "Kiln stopped while you were working. Continue from your last SUMMARY: finish what is open, then end with an updated SUMMARY."
        return self.build(task, task.request, "(continue from your last SUMMARY)", task.kind or "feature", Decision(False), note)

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

    # ---- a feature split into tasks: each its own execution (fresh session, own worktree and claim), all under one feature
    @staticmethod
    def _parts(text: str, out: str) -> list[dict] | None:
        """Independent parts of an approved spec, or None. Independence is checked here, not trusted: any shared path means no split."""
        if SPEC_APPROVED not in text or text.startswith(SUBTASK):
            return None  # only an approved spec splits, and never twice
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
        d.claims.release(task.id)
        d.notify.post(
            task,
            f"Split into {len(parts)} independent tasks: " + "; ".join(str(x.get("title", x["request"]))[:80] for x in parts),
        )
        for i, x in enumerate(parts, 1):
            req = f"{SUBTASK} {str(x['request']).strip()}\n\n{SPEC_APPROVED}\n{spec}"
            actor = (
                Actor("twin", task.trigger["actor"]) if task.trigger["source"] == "twin" else from_login(task.trigger["actor"])
            )
            src = "twin" if task.trigger["source"] == "twin" else "chat"
            self.start(Trigger(src, f"{task.trigger['key']}#{i}", req, actor, task.trigger["thread"], task.repo), task.feature)
        return task

    # ---- implement / check / review / rework
    def build(self, task: Task, text: str, plan: str, kind: str, pre, feedback: str = "") -> Task:
        """Implement, check, review, rework. Once the reviewer asks for changes, the draft PR opens and every round is on it: the
        findings as a review comment, the fix as commits, the next review after them (PLAN_TWIN.md phase 3). `running` stays set while
        this works, so a Kiln that stopped mid-way finds the task again (`recover`)."""
        task.running = True
        self.d.store.save(task)
        try:
            return self._build(task, text, plan, kind, pre, feedback)
        finally:
            task.running = False
            self.d.store.save(task)

    def _build(self, task: Task, text: str, plan: str, kind: str, pre, feedback: str = "") -> Task:
        d, cfg = self.d, self.d.cfg
        if not task.worktree:  # a person's "changes requested" reuses the PR's worktree
            wt, task.branch = d.worktrees.create(task.id, cfg.base_branch)
            task.worktree = str(wt)
            d.store.transition(task, State.CLAIMED, FACTORY, branch=task.branch)
        last_review, owed = None, []
        while True:
            role = "rework" if feedback else "implement"
            src, key = task.trigger["source"], task.trigger["key"]
            if role == "implement" and not plan:  # the whole request: the session triages, plans and builds it (kiln:work)
                names = ["work", *stage_names("implement", kind, src, key)]
                prompt = f"{self._skills(role, *names)}\n\n## Request\n{triage.wrap_untrusted(text)}"
            elif task.session and getattr(
                d.agents(role), "resumes", False
            ):  # the session has the request and its plan: only what is new
                prompt = f"{self._skills(role, *stage_names(role, kind, src, key))}\n\n## Feedback to answer\n{feedback or plan}"
            else:
                prompt = f"{self._skills(role, *stage_names(role, kind, src, key))}\n\n## Task\n{triage.wrap_untrusted(text)}\n\n## Plan\n{plan or '(yours, earlier in this session)'}\n\n## Feedback to answer\n{feedback or '(none)'}"
            try:
                out = self._call(task, role, prompt, EDIT, task.worktree, 3.0)
            except Exception as exc:  # noqa: BLE001 - a crashed, timed-out or refused session is never a pass: fail closed
                return self._escalate(task, [f"the {role} session failed: {type(exc).__name__}: {str(exc)[:200]}"])
            if found_summary := SUMMARY.findall(out):  # the compact record of decisions, requirements, done and open
                task.summary = found_summary[-1].strip()[:3000]
            if role == "implement" and (stops := STOP_STATUS.findall(out)):  # it stopped instead of guessing: a person answers
                if stops[-1] == "SPLIT" and (parts := self._parts(text, out)):
                    return self._run_subtasks(task, text, parts)
                if stops[-1] == "SPLIT":
                    return self._escalate(task, ["the split overlaps or is not readable; a person decides", out.strip()[-1200:]])
                if stops[-1] == "NEEDS_CONTEXT" and (
                    spec := SPEC.findall(out)
                ):  # approved in chat, it comes back as APPROVED SPEC
                    return self._escalate(task, ["spec for approval", spec[-1].strip()[:3000]], ask=True)
                return self._escalate(
                    task, [f"the session reported {stops[-1]}", out.strip()[-1200:]], ask=stops[-1] == "NEEDS_CONTEXT"
                )
            if role == "implement" and not plan:
                kind = task.kind = (KIND.findall(out) or ["feature"])[-1]
                try:  # the files it really changed: no other task may build on them until this one is done
                    d.claims.claim(task.id, d.worktrees.files(task.id, cfg.base_branch) or ["*"])
                except ClaimConflict as exc:
                    return self._escalate(task, [f"another task is changing the same files: {exc}"])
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
        if self.d.cfg.worktree_retention_days == 0:
            self.clean(t)
        return t

    def clean(self, t: Task) -> bool:
        """A finished task's worktree goes when it is safe to (`Worktrees.remove_if_safe`); its audit history and record stay."""
        if self.d.worktrees.remove_if_safe(t.id):  # kept, and asked again on a later tick: not logged each minute
            return False
        shutil.rmtree(self.d.cfg.state_dir / "sessions" / t.id, ignore_errors=True)  # a chat task's Claude Code sessions
        self.d.audit.append("worktree.removed", t.id, FACTORY, path=t.worktree)
        return True
