"""The multiplayer workforce (PLAN_MULTIPLAYER.md M2-M4), on the hub, next to the coordinator. Two or more twins build one feature at the
same time without touching the same file:

    split (contract + pieces) -> contract commit on factory/<feature> -> one claim and one `piece` job per twin
    -> checkpoints merged into the integration branch, the others told to rebase; change requests go to the owner, who decides
    -> all pieces done -> regenerate shared files, full checks, one combined review, findings to their owners -> one PR, every person a co-author

Rules code enforces: a checkpoint may only change its own piece's paths (or a shared file it holds the single-writer lease on); the contract
and generated files are never edited by a twin; a contract change needs a human (M-Q5); a file going back to an earlier version stops the
feature and asks a human in the thread (the loop safety net). Git runs in the hub's own clone of the repo (`repo`); pieces arrive as refs."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import twins as twinmod
from .actors import FACTORY, Actor, require_human
from .claims import ClaimConflict, _overlap
from .coordinator import Coordinator, Refused
from .triggers import Trigger

MAX_PIECES = 5
GENERATED = ("*.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "uv.lock", "Cargo.lock", "go.sum")
LEASE_SHARED_S = 600  # a hand-edited shared file (a route registry, a config) is one twin's for at most this long


class Halted(Refused):
    """The feature stopped for a person: a revert loop, a contract conflict."""


@dataclass(frozen=True)
class Piece:
    title: str
    request: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class Split:
    contract: dict[str, str]  # path -> content: the shared interfaces, stubs and types every piece builds against
    pieces: tuple[Piece, ...]


def _safe(path: str) -> bool:
    return bool(path) and not path.startswith(("/", "~")) and ".." not in Path(path).parts and not path.startswith(".git")


def parse_split(raw: str) -> Split | None:
    """The `split` skill's answer, checked here and not trusted: at least two pieces, disjoint paths, the contract owned by no piece,
    no generated file in anyone's hands. None means build it as one task."""
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
        contract = {str(c["path"]): str(c["content"]) for c in d.get("contract", [])}
        pieces = tuple(
            Piece(str(p.get("title", ""))[:80], str(p["request"]).strip(), tuple(str(x) for x in p["paths"])) for p in d["pieces"]
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not (2 <= len(pieces) <= MAX_PIECES and contract) or any(not p.request or not p.paths for p in pieces):
        return None
    every = [*contract, *(x for p in pieces for x in p.paths)]
    if not all(_safe(x) for x in every) or any(fnmatch.fnmatch(Path(x).name, g) for x in every for g in GENERATED):
        return None
    for i, a in enumerate(every):
        if any(_overlap(a, b) for b in every[i + 1 :]):
            return None  # two pieces, or a piece and the contract, share a path: one task, not a split
    return Split(contract, pieces)


def assign(pieces: tuple[Piece, ...], people: list[str], codeowners: list, consenting: set[str]) -> list[str]:
    """Who builds each piece (M-Q3): the owner of its files if that person's twin is on, else the person who asked (people[0]). Only as
    many twins as the work needs (T7): nobody is pulled in to be given something to do."""
    out = []
    for p in pieces:
        owners = [o for f in p.paths for o in twinmod.owners_of(f, codeowners) if o in consenting]
        out.append(owners[0] if owners else next((x for x in people if x in consenting), ""))
    if "" in out:
        raise Refused("a piece has nobody whose twin is on to build it")
    return out


class Git:
    def __init__(self, repo: str | Path, run=subprocess.run):
        self.repo, self._run = Path(repo), run

    def __call__(self, *args: str, cwd: str | Path | None = None, check: bool = True) -> str:
        p = self._run(["git", *args], cwd=cwd or self.repo, capture_output=True, text=True, check=False)
        if check and p.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {(p.stderr or p.stdout).strip()[-300:]}")
        return p.stdout


def compile_check(wt: Path, paths: list[str]) -> list[str]:
    """The contract must at least compile. shortcut: Python files only (py_compile); other languages need their repo's own check."""
    out = []
    for p in paths:
        if p.endswith(".py"):
            r = subprocess.run(["python3", "-m", "py_compile", str(wt / p)], capture_output=True, text=True, check=False)
            if r.returncode:
                out.append(f"{p}: {r.stderr.strip()[-200:]}")
    return out


class Workforce:
    def __init__(self, co: Coordinator, repo: str | Path, base: str, post: Callable[[str, str], None], run=subprocess.run):
        """`post(thread, text)`: a message into the feature's chat thread, as the factory."""
        self.co, self.git, self.base, self.post = co, Git(repo, run), base, post
        self.root = Path(co.root) / "integration"

    # ---- state
    def feature(self, fid: str) -> dict:
        with self.co.db.tx() as c:
            row = c.execute("SELECT body FROM features WHERE id = ?", (fid,)).fetchone()
        if not row:
            raise Refused("no such feature")
        return json.loads(row[0])

    def _save(self, f: dict) -> None:
        with self.co.db.tx() as c:
            if c.execute("SELECT 1 FROM features WHERE id = ?", (f["id"],)).fetchone():
                c.execute("UPDATE features SET body = ? WHERE id = ?", (json.dumps(f), f["id"]))
            else:
                c.execute("INSERT INTO features (id, body) VALUES (?, ?)", (f["id"], json.dumps(f)))

    def _tell(self, fid: str, to: str, body: dict) -> None:
        with self.co.db.tx() as c:
            seq = self.co.db.next(c, "messages")
            c.execute(
                "INSERT INTO messages (seq, feature, recipient, body, seen) VALUES (?, ?, ?, ?, 0)",
                (seq, fid, to, json.dumps(body)),
            )

    def _wt(self, fid: str) -> Path:
        return self.root / fid

    def _piece(self, login: str, job_id: str) -> tuple[dict, dict, dict]:
        j = self.co.job(login, job_id)
        if j["kind"] != "piece":
            raise Refused("that job is not a piece of a feature")
        f = self.feature(j["data"]["feature"])
        if f["state"] == "halted":
            raise Halted("this feature is stopped for a person: " + f.get("why", ""))
        return j, f, f["pieces"][j["data"]["piece"]]

    # ---- M2: contract first, then one claim and one job per piece
    def start(
        self, key: str, slug: str, split: Split, owners: list[str], thread: str, repo: str = "default", check=compile_check
    ) -> dict:
        fid = re.sub(r"[^\w-]", "-", slug)[:40] or "feature"
        branch, wt = f"factory/{fid}", self._wt(fid)
        self.git("worktree", "add", "-q", "-b", branch, str(wt), self.base)
        for path, content in split.contract.items():
            (wt / path).parent.mkdir(parents=True, exist_ok=True)
            (wt / path).write_text(content)
        if bad := check(wt, list(split.contract)):
            self.git("worktree", "remove", "--force", str(wt))
            self.git("branch", "-D", branch)
            raise Refused("the contract does not compile: " + "; ".join(bad))
        self.git("add", "-A", cwd=wt)
        self.git(
            "-c", "user.name=factory", "-c", "user.email=factory@localhost", "commit", "-q", "-m", f"Contract for {fid}", cwd=wt
        )
        claims = self.co._claims(repo)
        taken = []
        try:
            claims.claim(f"{fid}#contract", list(split.contract))
            taken.append(f"{fid}#contract")
            for i, p in enumerate(split.pieces):
                claims.claim(f"{fid}#{i}", list(p.paths))
                taken.append(f"{fid}#{i}")
        except ClaimConflict as exc:
            for t in taken:
                claims.release(t)
            raise Refused(f"cannot split: {exc}") from None
        digest = {p: hashlib.sha256(c.encode()).hexdigest()[:16] for p, c in split.contract.items()}
        f = {"id": fid, "key": key, "repo": repo, "branch": branch, "thread": thread, "state": "building", "contract": digest,
             "owners": owners, "leases": {}, "pieces": [{"title": p.title, "request": p.request, "paths": list(p.paths), "owner": o,
             "state": "building", "job": ""} for p, o in zip(split.pieces, owners, strict=True)]}  # fmt: skip
        for i, (p, o) in enumerate(zip(split.pieces, owners, strict=True)):
            trig = Trigger("twin", f"{key}#{i}", p.request, Actor("twin", o), thread, repo)
            f["pieces"][i]["job"] = self.co.enqueue(
                o, "piece", trig, pool=sorted(set(owners)), data={"feature": fid, "piece": i, "branch": branch}
            )
        self._save(f)
        self.co.audit.append("contract.recorded", fid, FACTORY, files=digest, owners=owners)
        self.post(thread, f"Split into {len(owners)} pieces on `{branch}` (contract committed): "
                  + "; ".join(f"{p.title or p.request[:40]} -> twin of {o}" for p, o in zip(split.pieces, owners, strict=True)))  # fmt: skip
        return f

    def change_contract(self, actor: Actor, fid: str, why: str) -> None:
        """Contract decisions are recorded; only a person changes one mid-flight (M-Q5). The change itself is a commit they make."""
        require_human(actor, "changing a feature's contract")
        self.co.audit.append("contract.changed", fid, actor, why=why)

    # ---- M3: checkpoints, sync, change requests, the revert safety net
    def lease_shared(self, login: str, job_id: str, path: str) -> None:
        """A short single-writer lease on a hand-edited shared file (M-Q4). Generated files and the contract are never leased."""
        j, f, _ = self._piece(login, job_id)
        if any(fnmatch.fnmatch(Path(path).name, g) for g in GENERATED) or path in f["contract"]:
            raise Refused(f"{path} is generated or part of the contract: no twin edits it")
        held = f["leases"].get(path)
        if held and held[0] != login and held[1] > self.co._clock():
            raise Refused(f"{path} is leased to the twin of {held[0]} for now")
        f["leases"][path] = [login, self.co._clock() + LEASE_SHARED_S]
        self._save(f)

    def migration_number(self, repo: str) -> int:
        """The next migration sequence number for a repo, handed out once (M-Q4)."""
        with self.co.db.tx() as c:
            return self.co.db.next(c, f"migration:{repo}")

    def checkpoint(self, login: str, job_id: str, ref: str) -> str:
        """Merge one green checkpoint (a commit on the piece's own branch) into the integration branch; tell the other twins to rebase.
        Returns the new integration head."""
        j, f, piece = self._piece(login, job_id)
        wt, now = self._wt(f["id"]), self.co._clock()
        changed = [x for x in self.git("diff", "--name-only", f"{f['branch']}...{ref}").splitlines() if x]
        mine = [*piece["paths"], *(p for p, (who, until) in f["leases"].items() if who == login and until > now)]
        outside = [x for x in changed if not any(_overlap(x, p) for p in mine)]
        if outside:
            raise Refused(f"outside your piece: {', '.join(outside[:5])}. Send a change request to its owner instead")
        with (
            self.co.db.tx() as c
        ):  # the safety net: a file returning to an earlier version means two twins are undoing each other
            for path in changed:
                h = self.git("rev-parse", f"{ref}:{path}", check=False).strip() or "deleted"
                hist = [
                    r[0]
                    for r in c.execute(
                        "SELECT hash FROM versions WHERE feature = ? AND path = ? ORDER BY seq", (f["id"], path)
                    ).fetchall()
                ]
                if hist and h != hist[-1] and h in hist[:-1]:
                    looped = path
                    break
            else:
                looped = ""
        if looped:
            return self._halt(f, f"{looped} went back to an earlier version: the twins are undoing each other's work")
        self.git("merge", "--no-ff", "--no-edit", "-q", ref, cwd=wt)
        head = self.git("rev-parse", "HEAD", cwd=wt).strip()
        with self.co.db.tx() as c:
            for path in changed:
                h = self.git("rev-parse", f"{head}:{path}", check=False).strip() or "deleted"
                c.execute(
                    "INSERT INTO versions (feature, path, seq, hash) VALUES (?, ?, ?, ?)",
                    (f["id"], path, self.co.db.next(c, "versions"), h),
                )
        for other in set(f["owners"]) - {login}:
            self._tell(f["id"], other, {"kind": "sync", "head": head, "from": login})
        self.co.audit.append("feature.checkpoint", f["id"], Actor("twin", login), head=head, files=changed)
        self.post(f["thread"], f"[twin of {login}] checkpoint merged into `{f['branch']}` ({len(changed)} file(s)).")
        return head

    def _halt(self, f: dict, why: str) -> str:
        f["state"], f["why"] = "halted", why
        self._save(f)
        self.co.audit.append("feature.halted", f["id"], FACTORY, why=why)
        self.post(f["thread"], f"Stopped both twins: {why}. A person decides how to go on.")
        raise Halted(why)

    def request_change(self, login: str, job_id: str, piece_no: int, text: str) -> None:
        """Ask the owner of another piece for a change in their paths. Never an edit: the owner decides (no loop to tune, M-Q9)."""
        _, f, _ = self._piece(login, job_id)
        to = f["pieces"][piece_no]["owner"]
        self._tell(f["id"], to, {"kind": "change", "piece": piece_no, "from": login, "text": text[:2000]})
        self.co.audit.append("feature.change_request", f["id"], Actor("twin", login), to=to, piece=piece_no)
        self.post(f["thread"], f"[twin of {login}] asked the twin of {to} for a change: {text[:300]}")

    def inbox(self, login: str, job_id: str) -> list[dict]:
        """What this twin has not read yet: rebase notices and change requests. Read between steps (live steering is OQ7)."""
        _, f, _ = self._piece(login, job_id)
        with self.co.db.tx() as c:
            rows = c.execute(
                "SELECT seq, body FROM messages WHERE feature = ? AND recipient = ? AND seen = 0 ORDER BY seq", (f["id"], login)
            ).fetchall()
            for seq, _ in rows:
                c.execute("UPDATE messages SET seen = 1 WHERE seq = ?", (seq,))
        return [json.loads(b) for _, b in rows]

    def done(self, login: str, job_id: str) -> bool:
        """This twin's piece is finished. True when every piece is: the feature is ready to integrate."""
        j, f, piece = self._piece(login, job_id)
        piece["state"] = "done"
        self._save(f)
        self.co.complete(login, job_id)
        return all(p["state"] == "done" for p in f["pieces"])

    # ---- M4: integration and the single PR
    def integrate(
        self,
        fid: str,
        checks: Callable[[Path], list[str]],
        review: Callable[[str, Path], object],
        open_pr: Callable[[str, str, str], str],
        regenerate: tuple[tuple[str, ...], ...] = (),
        emails: dict[str, str] | None = None,
    ) -> str:
        """Regenerate shared files once, run the full checks, one combined review. Blocking findings go back to the twins owning those
        files (one rework piece each); a clean round opens one PR with every person as co-author. Returns the PR url, or "" on rework."""
        f = self.feature(fid)
        if f["state"] == "halted" or not all(p["state"] == "done" for p in f["pieces"]):
            raise Refused("not every piece is done")
        wt = self._wt(fid)
        for argv in regenerate:
            subprocess.run(list(argv), cwd=wt, capture_output=True, text=True, check=False)
        self.git("add", "-A", cwd=wt)
        if self._dirty(wt):
            self.git(
                "-c",
                "user.name=factory",
                "-c",
                "user.email=factory@localhost",
                "commit",
                "-q",
                "-m",
                "Regenerate shared files",
                cwd=wt,
            )
        problems = checks(wt)
        if problems:
            return self._halt(f, "the integrated checks failed: " + "; ".join(problems[:3]))
        diff = self.git("diff", f"{self.base}...HEAD", cwd=wt)
        rev = review(diff, wt)
        blocking = list(getattr(rev, "blocking", []))
        if blocking:
            by_owner: dict[int, list[str]] = {}
            for x in blocking:
                i = next((n for n, p in enumerate(f["pieces"]) if any(_overlap(x.file, q) for q in p["paths"])), 0)
                by_owner.setdefault(i, []).append(f"{x.id} [{x.severity}] {x.file}: {x.summary}")
            for i, items in by_owner.items():
                p = f["pieces"][i]
                p["state"] = "rework"
                trig = Trigger(
                    "twin",
                    f"{f['key']}#{i}r",
                    p["request"] + "\n\nReview findings to answer:\n" + "\n".join(items),
                    Actor("twin", p["owner"]),
                    f["thread"],
                    f["repo"],
                )
                p["job"] = self.co.enqueue(
                    p["owner"],
                    "piece",
                    trig,
                    pool=sorted(set(f["owners"])),
                    data={"feature": fid, "piece": i, "branch": f["branch"]},
                )
            self._save(f)
            self.post(
                f["thread"], f"Combined review: {len(blocking)} blocking finding(s), each sent to the twin that owns the file."
            )
            return ""
        people = sorted(set(f["owners"]))
        trailers = "\n".join(f"Co-authored-by: {p} <{(emails or {}).get(p, p)}>" for p in people)
        self.git(
            "-c",
            "user.name=factory",
            "-c",
            "user.email=factory@localhost",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            f"Integrate {fid}\n\n{trailers}",
            cwd=wt,
        )
        body = (
            f"One feature, built by {', '.join(f'the twin of {p}' for p in people)}.\n\n"
            + "\n".join(f"- {p['title'] or p['request'][:80]} (twin of {p['owner']})" for p in f["pieces"])
            + f"\n\n{trailers}"
        )
        url = open_pr(f["branch"], f"{fid}: integrated feature", body)
        f["state"], f["pr"] = "pr", url
        self._save(f)
        self.co.audit.append("feature.pr", fid, FACTORY, url=url, coauthors=people)
        self.post(f["thread"], f"One draft PR for the whole feature: {url}. A person merges.")
        return url

    def _dirty(self, wt: Path) -> bool:
        return bool(self.git("status", "--porcelain", cwd=wt).strip())
