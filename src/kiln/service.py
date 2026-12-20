"""The conversation layer: what a person says in a chat thread becomes a task, and what Kiln needs from them comes back as a thread
message. It holds no policy: who may start work is `triggers.may_trigger`, what may be built is the pipeline's gate.

    @kiln build X       -> which repo? (asked if unclear) -> the person's twin discusses and proposes (if they opted in) -> "go" -> a task
    @kiln go            -> approves the twin's proposal, or a spec Kiln posted
    anything else          -> Claude Code, directly: one session per conversation in its own worktree (see `_talk`); asking it for a PR
                              runs the same gate, checks and blind review, then opens a draft PR
    @kiln twin on|off   -> the person's own opt-in; nobody else can turn a twin on for them (or `twins = [...]`, consent given at setup)
    @kiln twin pause|resume -> the person's always-on twin stops acting, and starts again
    any other message      -> an always-on twin reads it: "hand this to my twin" makes the person's twin take the thread over; a feature
                              or a bug fix is picked up by a twin, announced, and built (PLAN_TWIN.md phase 2)
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import intake
from . import persona as personamod
from . import twins as twinmod
from .actors import Actor, from_login
from .agents import AgentRunner
from .audit import AuditLog
from .chat import ChatAdapter, Message
from .config import Config
from .pipeline import SPEC_APPROVED, Pipeline, _Audited, _skill
from .repos import question, route
from .tasks import State, Task, TaskStore
from .triage import wrap_untrusted
from .triggers import APPROVE_WORDS, Trigger, may_trigger, parse_command

MAX_ROUNDS_PER_THREAD = 6  # answers a thread may feed back into one request before a person restates it
READ_ONLY = ("Read", "Grep", "Glob")
HELP = (
    "I'm Claude Code, working in your repository. Ask me about the code or tell me what to change, in plain words; when a change is"
    " ready, ask me to open a pull request. `@kiln twin on` brings your twin in."
)
CHAT_TURNS = 40  # the last messages of a conversation a fresh Claude Code session is given
IDLE_S = 24 * 3600  # a conversation quiet this long starts a fresh session next time (its worktree and changes stay)
NEW = re.compile(r"^\s*new\s*:\s*", re.I)  # `@kiln new: ...` starts over: new worktree, new session


@dataclass
class Convo:
    """One thread's conversation before a task exists (and while the twin and the person settle the request)."""

    key: str
    user: str
    request: str
    repo: str = ""
    phase: str = "repo"  # repo (asking which) | twin (discussing) | proposed (waiting for go) | running | chat (direct)
    replies: int = 0  # twin replies so far, capped by `twin_rounds`
    proposal: str = ""
    transcript: list[str] = field(default_factory=list)
    task: str = ""  # chat: the task whose worktree this conversation edits
    session: str = ""  # chat: the Claude Code session to resume
    last: float = 0.0  # chat: when the conversation last ran


class Service:
    def __init__(
        self,
        cfg: Config,
        adapter: ChatAdapter,
        pipeline_for: Callable[[str], Pipeline],
        store: TaskStore,
        audit: AuditLog,
        twins: twinmod.TwinStore,
        twin_agent: Callable[[], AgentRunner],
        make_profile: Callable[[str, str], twinmod.TwinProfile],
        clock: Callable[[], float] = time.time,
        intake_agent: Callable[[], AgentRunner] | None = None,
    ):
        self.cfg, self.adapter, self.pipeline_for, self.store, self.audit = cfg, adapter, pipeline_for, store, audit
        self.twins, self.twin_agent, self.make_profile, self.clock = twins, twin_agent, make_profile, clock
        self.intake_agent = intake_agent or twin_agent

    # ---- persistence of the pre-task conversation
    def _convo_path(self, key: str) -> Path:
        return self.cfg.state_dir / "convos" / (re.sub(r"[^\w-]", "_", key) + ".json")

    def _load(self, key: str) -> Convo | None:
        try:
            return Convo(**json.loads(self._convo_path(key).read_text()))
        except (FileNotFoundError, ValueError, TypeError):
            return None

    def _save(self, c: Convo) -> None:
        p = self._convo_path(c.key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(asdict(c)))

    # ---- entry
    def handle(self, msg: Message) -> None:
        if msg.user_is_bot:
            return
        cmd = parse_command(msg.text)
        if cmd is None:
            return self._observe(msg)
        verb, rest = cmd
        key = f"{msg.platform}:{msg.channel}:{msg.thread}"

        def say(text: str) -> None:
            self.adapter.post(msg.channel, msg.thread, text)

        if verb == "help":
            return say(HELP)
        if verb == "twin":
            return self._twin_consent(msg, rest, say)
        if not may_trigger(from_login(msg.user), self.cfg):
            self.audit.append("trigger.refused", "-", from_login(msg.user), key=key)
            return say("You are not on the list of people who can start work here.")
        if verb == "build":
            return self._build(msg, key, rest, say) if rest else say(HELP)
        if verb == "go":
            return self._go(msg, key, say)
        self._say(msg, key, rest, say)

    # ---- twin opt-in
    def _twin(self, who: str) -> twinmod.TwinProfile | None:
        """This person's twin: opted in in chat, or consented at setup (`twins`), its profile built on first use."""
        p = self.twins.get(who)
        if p is None and who in self.cfg.twins:
            repo = next(iter(self.cfg.registry().values())).path
            p = self.twins.opt_in(self.make_profile(str(repo), who))
            self.audit.append("twin.opt_in", "-", from_login(who), owns=list(p.owns), at="setup")
        return p

    def _twin_consent(self, msg: Message, arg: str, say) -> None:
        who = msg.user
        if arg.lower() in ("pause", "resume"):
            p = self.twins.set_paused(who, arg.lower() == "pause") if self._twin(who) else None
            if not p:
                return say("You have no twin. Consent is given at setup, or with `@kiln twin on`.")
            self.audit.append(f"twin.{arg.lower()}", "-", from_login(who))
            return say(
                f"[{p.actor.label}] "
                + ("Paused: I will not pick anything up until `@kiln twin resume`." if p.paused else "Back on.")
            )
        if arg.lower() == "on":
            repo = next(iter(self.cfg.registry().values())).path  # shortcut: ownership read from the default repo only
            p = self.twins.opt_in(self.make_profile(str(repo), who))
            self.audit.append("twin.opt_in", "-", from_login(who), owns=list(p.owns))
            say(
                f"[{p.actor.label}] I am on. I will talk through your requests with you before anything is built. `@kiln twin off` removes me."
            )
        elif arg.lower() == "off":
            self.twins.opt_out(who)
            personamod.PersonaStore(self.cfg.state_dir / "personas").delete(who)
            self.audit.append("twin.opt_out", "-", from_login(who))
            say("Your twin is off and its profile is deleted.")
        else:
            say("`@kiln twin pause`, `resume`, `on` or `off`: only for yourself.")

    def _persona(self, who: str) -> str:
        return personamod.PersonaStore(self.cfg.state_dir / "personas").get(who).prompt()

    # ---- the always-on twin (PLAN_TWIN.md phase 2)
    def _observe(self, msg: Message) -> None:
        """A message nobody addressed to Kiln. A handoff wakes the writer's own twin; otherwise, once per thread, a twin classes it
        and picks up a feature or a bug fix. shortcut: the writer's own twin, else the first active one, picks it up; choosing by
        ownership of the files needs triage first."""
        key = f"{msg.platform}:{msg.channel}:{msg.thread}"
        if intake.is_handoff(msg.text):
            prof = self._twin(msg.user)
            if prof and not prof.paused:
                self._handoff(msg, key, prof)
            return
        active = [
            p
            for p in (self._twin(w) for w in dict.fromkeys([msg.user, *self.cfg.twins, *(x.developer for x in self.twins.all())]))
            if p and not p.paused
        ]
        if not active or self._load(key) or any(t.trigger["key"] == key for t in self.store.all()):
            return  # no twin on, or this thread is already a conversation or a task: one pickup per thread
        kind = intake.classify(self.intake_agent(), msg.text, str(self.cfg.repo))
        self.audit.append("twin.intake", "-", from_login(msg.user), key=key, kind=kind)
        if kind in intake.WORK:
            prof = next((p for p in active if p.developer == msg.user), active[0])
            self._act(prof, msg, key, msg.text, f"I see a {'bug fix' if kind == 'bug' else 'feature'} here")

    def _handoff(self, msg: Message, key: str, prof: twinmod.TwinProfile) -> None:
        """The twin reads the whole thread (through the platform where it can, OQ22) and carries on from it."""
        lines = [f"{m.user}: {m.text}" for m in self.adapter.history(msg.channel, msg.thread) if not intake.is_handoff(m.text)]
        thread = "\n".join(lines[-CHAT_TURNS:]) or msg.text
        self._act(
            prof, msg, key, f"Continue the work discussed in this thread.\n\n{thread}", f"{msg.user} handed this thread to me"
        )

    def _act(self, prof: twinmod.TwinProfile, msg: Message, key: str, text: str, why: str) -> None:
        def say(t: str) -> None:
            self.adapter.post(msg.channel, msg.thread, t)

        actor = Actor("twin", prof.developer)
        if prof.developer not in self.cfg.triggerers:
            self.audit.append("trigger.refused", "-", actor, key=key)
            return
        repo = route(text, self.cfg) or (next(iter(self.cfg.registry())) if len(self.cfg.registry()) == 1 else "")
        if not repo:
            self._save(Convo(key, prof.developer, text, "", "repo"))
            return say(f"[{actor.label}] {why}. {question(self.cfg)}")
        prof.perform("build")
        self.audit.append("twin.act", "-", actor, key=key, why=why, repo=repo)
        first = msg.text.strip().splitlines()[0][:160] if msg.text.strip() else ""
        say(
            f'[{actor.label}] {why}: "{first}". I will build it in {repo} and post the PR here. Infra, design and contract changes wait for {prof.developer}.'
        )
        self._save(Convo(key, prof.developer, text, repo, "running"))
        self.pipeline_for(repo).start(Trigger("twin", key, text, actor, f"{msg.channel}/{msg.thread}", repo))

    # ---- a new request
    def _build(self, msg: Message, key: str, text: str, say) -> None:
        repo = route(text, self.cfg)
        convo = Convo(key, msg.user, text, repo or "", "repo" if repo is None else "twin")
        if repo is None:
            self._save(convo)
            return say(question(self.cfg))
        self._begin(convo, msg, say)

    def _begin(self, convo: Convo, msg: Message, say) -> None:
        if self._twin(convo.user):
            convo.phase = "twin"
            convo.transcript = [f"{convo.user}: {convo.request}"]
            self._twin_turn(convo, say)
        else:
            self._start(convo, convo.request, msg)

    def _start(self, convo: Convo, text: str, msg: Message) -> None:
        convo.phase = "running"
        self._save(convo)
        self.pipeline_for(convo.repo).start(
            Trigger("chat", convo.key, text, from_login(convo.user), f"{msg.channel}/{msg.thread}", convo.repo)
        )

    # ---- the twin's turn
    def _twin_turn(self, convo: Convo, say) -> None:
        prof = self._twin(convo.user)
        final = convo.replies >= self.cfg.twin_rounds
        repos = "\n".join(f"- {n}: {r.description}" for n, r in self.cfg.registry().items())
        prompt = (
            f"{_skill('twin')}\n\n## You are the twin of {convo.user}\n"
            f"Owns: {', '.join(prof.owns) or '-'}\nConventions: {'; '.join(prof.conventions) or '-'}\n"
            f"Preferences: {'; '.join(prof.preferences) or '-'}\nPast decisions: {'; '.join(prof.chat_decisions) or '-'}\n"
            f"## How {convo.user} works\n{self._persona(convo.user) or '-'}\n\n"
            f"## Repositories\n{repos}\nThe request is for: {convo.repo}\n\n## Thread so far\n{wrap_untrusted(chr(10).join(convo.transcript))}"
            + ("\n\nThis is the last round: answer with PROPOSAL:." if final else "")
        )
        try:
            agent = _Audited(self.twin_agent(), self.audit, "-", "twin")
            out = agent.run(
                prompt, allowed_tools=READ_ONLY, timeout_s=600, max_cost_usd=0.5, cwd=str(self.cfg.for_repo(convo.repo).repo)
            ).strip()
        except Exception as exc:  # noqa: BLE001 - fail closed: nothing starts without the discussion
            self._save(convo)
            return say(f"[twin of {convo.user}] I could not answer ({type(exc).__name__}). A person needs to take this one.")
        label = twinmod.TwinProfile(convo.user, True).actor.label
        if out.upper().startswith("PROPOSAL:"):
            convo.proposal, convo.phase = out[9:].strip(), "proposed"
            say(f"[{label}] I will build this:\n{convo.proposal}\n\nReply `@kiln go` to start, or tell me what to change.")
        else:
            convo.replies += 1
            convo.phase = "twin"
            convo.transcript.append(f"twin: {out}")
            if final:  # the cap is the cap: fall back to the person's own words and let them decide
                convo.proposal, convo.phase = convo.request, "proposed"
                say(
                    f"[{label}] {out[:1200]}\n\nWe are at the round limit. Reply `@kiln go` to build your original request, or restate it."
                )
            else:
                say(f"[{label}] {out[:1500]}")
        self._save(convo)

    # ---- go and replies
    def _awaiting(self, key: str) -> Task | None:
        """The latest task in this thread (or one split from it), if it is waiting on an answer."""
        mine = [t for t in self.store.all() if t.trigger["key"] == key or t.trigger["key"].startswith(key + "#")]
        return mine[-1] if mine and mine[-1].state is State.ESCALATED and mine[-1].awaiting else None

    def _go(self, msg: Message, key: str, say) -> None:
        if task := self._awaiting(key):
            return self._resume(task, "go", msg, say)
        convo = self._load(key)
        if not convo or convo.phase not in ("twin", "proposed"):
            return say("There is nothing waiting for a go in this thread.")
        if msg.user != convo.user:
            return say(f"Only {convo.user} can start this one.")
        prof = self._twin(convo.user)
        if prof:
            prof.perform("build")  # a twin builds only what its person agreed to
            self.audit.append("twin.build", "-", prof.actor, key=key, by=msg.user)
        text = convo.proposal or f"{convo.request}\n\nDiscussion:\n" + "\n".join(convo.transcript)
        self._start(convo, text, msg)

    def _say(self, msg: Message, key: str, text: str, say) -> None:
        convo = self._load(key)
        if convo and convo.phase == "chat":
            return self._talk(msg, key, text, say, convo)
        if convo and convo.phase == "repo":
            convo.repo = route(text, self.cfg) or ""
            if not convo.repo:
                return say(question(self.cfg))
            return self._begin(convo, msg, say)
        if convo and convo.phase in ("twin", "proposed"):
            convo.transcript.append(f"{msg.user}: {text}")
            convo.phase = "twin"
            return self._twin_turn(convo, say)
        if task := self._awaiting(key):
            return self._resume(task, text, msg, say)
        self._talk(msg, key, text, say, None)

    # ---- direct chat with Claude Code
    def _talk(self, msg: Message, key: str, text: str, say, convo: Convo | None) -> None:
        """One conversation = one worktree = one Claude Code session, resumed message after message. A fresh session: the first message,
        after a PR or a hard stop (a new worktree too), after a day of quiet, or `new:` (a new worktree too). Naming another repo moves
        the conversation to a worktree of that repo."""
        fresh = bool(NEW.match(text))
        text = NEW.sub("", text)
        convo = convo or Convo(key, msg.user, text, phase="chat")
        if convo.repo and convo.repo not in self.cfg.registry():
            convo.repo, fresh = "", True  # the repo was removed from the config since this conversation began
        named = route(text, self.cfg) if len(self.cfg.registry()) > 1 else None
        if named and convo.repo and named != convo.repo:
            fresh = True
        project = getattr(self.adapter, "project", None)  # the Kiln app files each thread under a project (a repo)
        filed = project(msg.thread) if project else ""
        convo.repo = named or convo.repo or route(text, self.cfg) or (filed if filed in self.cfg.registry() else "")
        if convo.repo and not filed and (file := getattr(self.adapter, "file", None)):
            file(msg.thread, convo.repo)  # the app lists the thread under the project Kiln works in
        if not convo.repo:
            self._save(convo)
            return say(question(self.cfg))
        pipe = self.pipeline_for(convo.repo)
        task = self.store.get(convo.task) if convo.task else None
        if fresh and task and task.state is State.CLAIMED:
            self.store.transition(task, State.CLOSED, from_login(msg.user), replaced=True)  # its worktree stays on disk
        if fresh or task is None or task.repo != convo.repo or self.store.get(task.id).state is not State.CLAIMED:
            convo.replies += 1
            trigger = Trigger(
                "chat", f"{key}~{convo.replies}", text, from_login(msg.user), f"{msg.channel}/{msg.thread}", convo.repo
            )
            task = pipe.open_chat(trigger)
            if task is None:
                return say("You are not on the list of people who can start work here.")
            convo.task, convo.session = task.id, ""
        now = self.clock()
        if convo.last and now - convo.last > IDLE_S:
            convo.session = ""
        self._save(convo)
        prompt = wrap_untrusted(f"{msg.user}: {text}")  # a resumed session already has the skill and the conversation
        try:
            if not convo.session:
                raise LookupError("no session yet")
            out, sid = pipe.chat(task, prompt, convo.session, **self._steps(msg))
        except LookupError:
            out, sid = self._fresh(pipe, task, convo, msg, text, say, fresh)
        except Exception:  # noqa: BLE001 - a session that cannot be resumed (gone, corrupt): start fresh once
            out, sid = self._fresh(pipe, task, convo, msg, text, say, fresh)
        if out is None:
            return
        convo.session, convo.last = sid, now
        self._save(convo)
        out = out.strip()
        body, _, last = out.rpartition("\n")
        pr = last.strip() if last.strip().startswith("OPEN_PR:") else ""
        reply = (body if pr else out).strip()
        if reply:
            say(reply[: getattr(self.adapter, "max_text", 3500)])
        if pr:
            say("Running the checks and a blind review before opening the PR.")
            pipe.ship(task, pr.removeprefix("OPEN_PR:").strip())

    def _steps(self, msg: Message) -> dict:
        """What a chat that has them adds to a Claude Code call: live steps (`step`, the Kiln app) and the thread's attached files
        (`uploads`, mounted read-only at /uploads). Other chats get only the answer."""
        step, uploads = getattr(self.adapter, "step", None), getattr(self.adapter, "uploads", None)
        extra = {"on_step": lambda text: step(msg.channel, msg.thread, text)} if step else {}
        folder = uploads(msg.thread) if uploads else None
        return {**extra, **({"uploads": folder} if folder else {})}

    def _fresh(self, pipe, task, convo: Convo, msg: Message, text: str, say, alone: bool) -> tuple[str | None, str]:
        """A new session: the chat skill plus the conversation so far (just this message after `new:`)."""
        lines = [] if alone else [f"{m.user}: {m.text}" for m in self.adapter.history(msg.channel, msg.thread)][-CHAT_TURNS:]
        if not lines or not lines[-1].endswith(text):
            lines.append(f"{msg.user}: {text}")
        prompt = f"{_skill('chat')}\n\n## Repository: {convo.repo}\n\n## Conversation\n{wrap_untrusted(chr(10).join(lines))}"
        try:
            return pipe.chat(task, prompt, **self._steps(msg))
        except Exception as exc:  # noqa: BLE001 - say why in the chat; the conversation carries on with the next message
            say(f"Claude Code could not answer: {type(exc).__name__}: {str(exc)[:300]}")
            return None, ""

    def _resume(self, task: Task, answer: str, msg: Message, say) -> None:
        """An answer to what Kiln asked becomes a new task for the same thread, from the original request plus the Q and A.
        Triage and the gate run again from scratch, so an answer can never talk the pipeline past a hard stop."""
        key = task.trigger["key"]
        if sum(t.trigger["key"] == key for t in self.store.all()) > MAX_ROUNDS_PER_THREAD:
            return say("This thread has gone back and forth too many times. Please restate the request in a new message.")
        reason, detail = (task.escalation + ["", ""])[:2]
        if reason == "spec for approval" and answer.strip().lower().rstrip(".!") in APPROVE_WORDS:
            text = f"{task.request}\n\n{SPEC_APPROVED}\n{detail}"
        else:
            text = f"{task.request}\n\nKiln asked:\n{detail}\n\nAnswer from {msg.user}:\n{answer}"
        self.audit.append("task.resumed", task.id, from_login(msg.user), key=key)
        trig = Trigger("chat", key, text, from_login(msg.user), task.trigger["thread"], task.repo)
        self.pipeline_for(task.repo).start(trig, task.feature)  # a new execution of the same feature: a fresh session (rule 11)
