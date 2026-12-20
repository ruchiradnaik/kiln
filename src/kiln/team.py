"""The hub's people, invites, groups and members (PLAN_TEAM_CHAT.md C1, Design items 4 and 6). One `Team` over the hub's chat tables:

- **People** join with a one-time code from the operator (`kiln team invite`), valid a day. Joining gives them a token; only its sha256 is
  kept here. `kiln team remove` revokes it at once. Their login is their GitHub login, read on their own machine (`gh api user`).
- **Groups** are projects: repositories, members, threads. Only a group's owners add and remove people (TC-Q9). A member sees a group's
  threads from the moment they were added, never before. A thread with no group is the whole hub's, seen from the moment one joined.
- **Repository access** goes to GitHub only when an owner presses *Invite to repositories*: `push`, never more (TC-Q7), with the hub
  operator's own `gh` sign-in. Removing someone from a group keeps their access unless the owner asks, and then only for the repos Kiln
  invited them to (TC-Q8).
- Every invite, join, add, repository invitation and removal is an audit event naming who did it."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import uuid
from collections.abc import Callable

from .actors import Actor
from .db import SqlChat

INVITE_S = 86400  # an invite code is good for a day
LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")  # a GitHub login
REPO = re.compile(r"^[\w.-]+/[\w.-]+$")
ROLES = ("owner", "member")

Run = Callable[[list[str]], tuple[int, str]]


class Refused(PermissionError):
    pass


def _h(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def admin_link(repo: str) -> str:
    """Where a repository's admin sends the invitation by hand."""
    return f"https://github.com/{repo}/settings/access"


class Team:
    def __init__(self, chat: SqlChat, audit, operator: str, run: Run | None = None):
        """`audit`: anything with AuditLog's `append`. `run`: argv -> (code, output), for `gh` with the operator's sign-in."""
        self.chat, self.db, self.audit, self.operator, self.clock = chat, chat.db, audit, operator, chat.clock
        self.run = run or _gh

    def _log(self, event: str, by: str, **data) -> None:
        self.audit.append(event, "-", Actor("human", by), **data)

    # ---- people
    def invite(self, email: str, trigger: bool = False, by: str = "") -> str:
        """A one-time code for this person, good for a day. `trigger`: they may start work (only the operator, from `kiln team`)."""
        email = email.strip()
        if "@" not in email or len(email) > 254:
            raise ValueError("an invite needs an email address")
        code = secrets.token_urlsafe(12)
        by = by or self.operator
        with self.db.tx() as c:
            c.execute(
                "INSERT INTO chat_invites VALUES (?, ?, ?, ?, ?, ?)",
                (_h(code), email, int(trigger), self.clock() + INVITE_S, 0, by),
            )
        self._log("team.invite", by, email=email, trigger=trigger)
        return code

    def join(self, code: str, github: str) -> tuple[str, str]:
        """(login, token) for a valid, unused, unexpired code. The code is spent either way it is used: it never works twice."""
        if not LOGIN.match(github or ""):
            raise Refused("that is not a GitHub login")
        login, token = github.lower(), secrets.token_urlsafe(32)
        with self.db.tx() as c:
            row = c.execute("SELECT email, trig, expires, used FROM chat_invites WHERE code = ?", (_h(code.strip()),)).fetchone()
            if not row or row[3] or row[2] < self.clock():
                raise Refused("that invite code is not valid (used, expired or mistyped)")
            have = c.execute("SELECT revoked FROM chat_people WHERE login = ?", (login,)).fetchone()
            if have and not have[0]:
                raise Refused(f"{login} has already joined this hub")
            c.execute("UPDATE chat_invites SET used = 1 WHERE code = ?", (_h(code.strip()),))
            c.execute("DELETE FROM chat_people WHERE login = ?", (login,))
            since = (c.execute("SELECT value FROM counters WHERE name = 'chat'").fetchone() or (0,))[0]
            c.execute(
                "INSERT INTO chat_people VALUES (?, ?, ?, ?, ?, ?, ?)",
                (login, github, _h(token), self.clock(), since + 1, 0, row[1]),
            )
        self._log("team.join", login, email=row[0], github=github)
        return login, token

    def ensure(self, token: str = "") -> str:
        """The operator's own token for their Kiln app on the hub machine: `token` when it is still theirs, else a new one."""
        if token:
            try:
                if self.who(token) == self.operator:
                    return token
            except Refused:
                pass
        token = secrets.token_urlsafe(32)
        with self.db.tx() as c:
            had = c.execute("SELECT since FROM chat_people WHERE login = ?", (self.operator,)).fetchone()
            c.execute("DELETE FROM chat_people WHERE login = ?", (self.operator,))
            c.execute("INSERT INTO chat_people VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (self.operator, self.operator, _h(token), self.clock(), had[0] if had else 1, 0, 0))  # fmt: skip
        return token

    def who(self, token: str) -> str:
        if not token:
            raise Refused("no token")
        with self.db.tx() as c:
            row = c.execute("SELECT login FROM chat_people WHERE token = ? AND revoked = 0", (_h(token),)).fetchone()
        if not row:  # looked up by its hash: the token itself is never compared or stored
            raise Refused("unknown or revoked token")
        return row[0]

    def remove(self, login: str, by: str = "") -> bool:
        """Revoke this person's token at once and take them out of every group. Their repository access is left as it is."""
        by = by or self.operator
        with self.db.tx() as c:
            hit = c.execute("SELECT 1 FROM chat_people WHERE login = ? AND revoked = 0", (login,)).fetchone()
            c.execute("UPDATE chat_people SET revoked = 1 WHERE login = ?", (login,))
            c.execute("DELETE FROM chat_members WHERE login = ?", (login,))
        if hit:
            self._log("team.remove", by, person=login)
        return bool(hit)

    def people(self) -> list[dict]:
        with self.db.tx() as c:
            rows = c.execute("SELECT login, github FROM chat_people WHERE revoked = 0 ORDER BY login").fetchall()
        return [{"login": a, "github": g} for a, g in rows]

    def triggerers(self) -> list[str]:
        """People the operator invited with `--trigger`: they may start work, as if listed in `triggerers`."""
        with self.db.tx() as c:
            return [r[0] for r in c.execute("SELECT login FROM chat_people WHERE revoked = 0 AND trig = 1").fetchall()]

    def _github(self, c, login: str) -> str:
        row = c.execute("SELECT github FROM chat_people WHERE login = ? AND revoked = 0", (login,)).fetchone()
        if not row:
            raise Refused(f"{login} has not joined this hub")
        return row[0]

    # ---- groups and members
    def _role(self, c, group: str, login: str) -> str:
        row = c.execute("SELECT role FROM chat_members WHERE grp = ? AND login = ?", (group, login)).fetchone()
        return row[0] if row else ""

    def _owner(self, c, group: str, login: str) -> None:
        if self._role(c, group, login) != "owner":
            raise Refused("only the group's owners add and remove people")

    def create_group(self, by: str, name: str, repos: list[str]) -> str:
        name, repos = str(name).strip()[:80], [str(r).strip() for r in repos if str(r).strip()]
        if not name or any(not REPO.match(r) for r in repos):
            raise ValueError("a group needs a name, and its repositories as owner/name")
        gid = uuid.uuid4().hex[:10]
        with self.db.tx() as c:
            github = self._github(c, by)
            c.execute("INSERT INTO chat_groups VALUES (?, ?, ?)", (gid, name, json.dumps(repos)))
            c.execute("INSERT INTO chat_members VALUES (?, ?, ?, ?, ?)", (gid, by, github, "owner", 0))  # the owner sees it all
        self._log("group.create", by, group=gid, name=name, repos=repos)
        return gid

    def groups(self, login: str) -> list[dict]:
        """The groups this person is in, with their role, the members, and the repositories."""
        with self.db.tx() as c:
            mine = c.execute("SELECT grp, role FROM chat_members WHERE login = ?", (login,)).fetchall()
            out = []
            for gid, role in mine:
                g = c.execute("SELECT name, repos FROM chat_groups WHERE id = ?", (gid,)).fetchone()
                if not g:
                    continue
                ms = c.execute("SELECT login, github, role FROM chat_members WHERE grp = ? ORDER BY login", (gid,)).fetchall()
                out.append({"id": gid, "name": g[0], "repos": json.loads(g[1]), "role": role,
                            "members": [{"login": a, "github": b, "role": r} for a, b, r in ms]})  # fmt: skip
        return sorted(out, key=lambda g: g["name"].lower())

    def add_member(self, by: str, group: str, login: str, role: str = "member") -> None:
        """An owner adds someone who has joined the hub. They see the group's threads from now on, not before."""
        if role not in ROLES:
            raise ValueError("role is owner or member")
        with self.db.tx() as c:
            self._owner(c, group, by)
            github = self._github(c, login)
            if self._role(c, group, login):
                c.execute("UPDATE chat_members SET role = ? WHERE grp = ? AND login = ?", (role, group, login))
            else:
                since = (c.execute("SELECT value FROM counters WHERE name = 'chat'").fetchone() or (0,))[0]
                c.execute("INSERT INTO chat_members VALUES (?, ?, ?, ?, ?)", (group, login, github, role, since + 1))
        self._log("group.add", by, group=group, person=login, role=role)

    def remove_member(self, by: str, group: str, login: str, repos: bool = False) -> list[dict]:
        """Their chat in the group stops at once. With `repos`, Kiln also takes back the access it gave them to this group's repos (and
        only that). Returns what happened per repo."""
        with self.db.tx() as c:
            self._owner(c, group, by)
            owners = [
                r[0] for r in c.execute("SELECT login FROM chat_members WHERE grp = ? AND role = 'owner'", (group,)).fetchall()
            ]
            if owners == [login]:
                raise Refused("a group keeps at least one owner")
            github = (
                c.execute("SELECT github FROM chat_members WHERE grp = ? AND login = ?", (group, login)).fetchone() or ("",)
            )[0]
            c.execute("DELETE FROM chat_members WHERE grp = ? AND login = ?", (group, login))
            ours = c.execute(
                "SELECT repo, state, invitation FROM chat_repo_invites WHERE grp = ? AND login = ?", (group, login)
            ).fetchall()
        done = []
        for repo, state, invitation in ours if repos and github else []:
            if state == "invited" and invitation:  # not accepted yet: withdraw the invitation
                rc, _ = self.run(["gh", "api", "-X", "DELETE", f"repos/{repo}/invitations/{invitation}"])
            else:
                rc, _ = self.run(["gh", "api", "-X", "DELETE", f"repos/{repo}/collaborators/{github}"])
            done.append({"repo": repo, "removed": rc == 0})
            if rc == 0:
                with self.db.tx() as c:
                    c.execute("DELETE FROM chat_repo_invites WHERE grp = ? AND login = ? AND repo = ?", (group, login, repo))
        self._log("group.remove", by, group=group, person=login, repos=[d["repo"] for d in done if d["removed"]])
        return done

    # ---- repository access (only when an owner presses Invite to repositories)
    def repo_access(self, by: str, group: str, login: str) -> list[dict]:
        """What the People panel shows for one person: per repo, `none`, `invited`, `has_access` or `needs_admin` (with the link).
        An invitation that was accepted since is checked with GitHub (a read)."""
        with self.db.tx() as c:
            if not self._role(c, group, by):
                raise Refused("not your group")
            repos = json.loads((c.execute("SELECT repos FROM chat_groups WHERE id = ?", (group,)).fetchone() or ("[]",))[0])
            github = (
                c.execute("SELECT github FROM chat_members WHERE grp = ? AND login = ?", (group, login)).fetchone() or ("",)
            )[0]
            have = dict(
                c.execute("SELECT repo, state FROM chat_repo_invites WHERE grp = ? AND login = ?", (group, login)).fetchall()
            )
        out = []
        for repo in repos:
            state = have.get(repo, "none")
            if state == "invited" and github and self.run(["gh", "api", f"repos/{repo}/collaborators/{github}"])[0] == 0:
                state = "has_access"
                with self.db.tx() as c:
                    c.execute(
                        "UPDATE chat_repo_invites SET state = ? WHERE grp = ? AND login = ? AND repo = ?",
                        (state, group, login, repo),
                    )
            out.append(
                {"repo": repo, "state": state, "permission": "push", "link": admin_link(repo) if state == "needs_admin" else ""}
            )
        return out

    def invite_repos(self, by: str, group: str, login: str) -> list[dict]:
        """Per repo of the group: `PUT /repos/{owner}/{repo}/collaborators/{github}` with `permission: push`, as the hub's operator."""
        with self.db.tx() as c:
            self._owner(c, group, by)
            row = c.execute("SELECT github FROM chat_members WHERE grp = ? AND login = ?", (group, login)).fetchone()
            if not row:
                raise Refused(f"{login} is not in this group")
            github, repos = row[0], json.loads(c.execute("SELECT repos FROM chat_groups WHERE id = ?", (group,)).fetchone()[0])
        out = []
        for repo in repos:
            rc, body = self.run(["gh", "api", "-X", "PUT", f"repos/{repo}/collaborators/{github}", "-f", "permission=push"])
            invitation = ""
            if rc != 0:
                state = "needs_admin"  # the operator is not an admin of it (403), or cannot see it (404)
            elif body.strip():
                state, invitation = "invited", str(json.loads(body).get("id", ""))  # 201: GitHub sent them an invitation
            else:
                state = "has_access"  # 204: already a collaborator
            if state != "needs_admin":
                with self.db.tx() as c:
                    c.execute("DELETE FROM chat_repo_invites WHERE grp = ? AND login = ? AND repo = ?", (group, login, repo))
                    if state == "invited":  # only what Kiln itself gave is ever taken back (TC-Q8)
                        c.execute("INSERT INTO chat_repo_invites VALUES (?, ?, ?, ?, ?)", (group, login, repo, state, invitation))
            out.append(
                {"repo": repo, "state": state, "permission": "push", "link": admin_link(repo) if state == "needs_admin" else ""}
            )
        self._log(
            "group.repos_invited", by, group=group, person=login, github=github, result={o["repo"]: o["state"] for o in out}
        )
        return out

    # ---- what each person sees
    def _visible(self, login: str) -> dict[str, int]:
        """thread -> the first message number this person may read in it. shortcut: reads every thread's group per call; index the
        threads by group if a hub ever has many thousands."""
        with self.db.tx() as c:
            p = c.execute("SELECT since FROM chat_people WHERE login = ? AND revoked = 0", (login,)).fetchone()
            if not p:
                raise Refused("unknown or revoked person")
            mine = dict(c.execute("SELECT grp, since FROM chat_members WHERE login = ?", (login,)).fetchall())
            rows = c.execute("SELECT id, grp FROM chat_threads").fetchall()
        return {t: (mine[g] if g else p[0]) for t, g in rows if not g or g in mine}

    def threads(self, login: str) -> list[dict]:
        see = self._visible(login)
        return [t for t in self.chat.threads(limit=500) if t["id"] in see and self._seen(t["id"], see[t["id"]])]

    def _seen(self, thread: str, first: int) -> bool:
        return bool(self.chat._rows("thread = ? AND seq >= ?", (thread, first))[:1])

    def messages(self, login: str, thread: str = "", after: int = 0) -> list[dict]:
        """One thread's messages after `after`, or (no thread) every thread's: only what this person may read."""
        see = self._visible(login)
        rows = self.chat.messages(thread, after) if thread else self.chat.since(after)
        return [r for r in rows if r["thread"] in see and r["seq"] >= see[r["thread"]]]

    def post(self, login: str, thread: str, text: str, project: str = "", group: str = "") -> int:
        """A person's message; the author is who the token says, never what the request says."""
        have = self.chat.group_of(thread)
        if have is None:  # a new thread: in a group this person is in, or the whole hub's
            if group:
                with self.db.tx() as c:
                    if not self._role(c, group, login):
                        raise Refused("not your group")
        elif thread not in self._visible(login):
            raise Refused("not your thread")
        return self.chat.post(thread, login, text, project=project, group=group if have is None else have)

    def sections(self, login: str, value: list | None = None) -> list:
        """This person's own sidebar sections, [{"name", "groups": [ids]}]; nobody else's sidebar changes."""
        with self.db.tx() as c:
            if value is not None:
                value = [{"name": str(s.get("name", ""))[:60], "groups": [str(g) for g in s.get("groups", [])][:200]}
                         for s in value[:50] if isinstance(s, dict)]  # fmt: skip
                c.execute("DELETE FROM chat_sections WHERE login = ?", (login,))
                c.execute("INSERT INTO chat_sections VALUES (?, ?)", (login, json.dumps(value)))
                return value
            row = c.execute("SELECT body FROM chat_sections WHERE login = ?", (login,)).fetchone()
        return json.loads(row[0]) if row else []


def _gh(argv: list[str]) -> tuple[int, str]:
    import subprocess  # noqa: PLC0415

    p = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    return p.returncode, (p.stdout or "") if p.returncode == 0 else (p.stderr or "")
