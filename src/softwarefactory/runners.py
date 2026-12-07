"""GitHub Actions runners as the worker transport. A job a person's twin must do (a task, a multiplayer piece) runs as one GitHub
Actions job on a just-in-time self-hosted runner on that person's machine:

    machine: lease a job from the coordinator -> ask it for a runner
    hub:     POST /repos/{o}/{r}/actions/runners/generate-jitconfig (one job, then GitHub removes it), dispatch the worker workflow
             with `runs-on: factory-<person>` and the job id
    machine: start the runner from a fresh copy of the runner install with `run.sh --jitconfig`; it takes the one job, runs
             `factory work --job <id>` (OrbStack sandbox, the person's own Claude sign-in), and exits; the copy is deleted

GitHub gives every job its log, its UI and its run record; the person's token and the code stay on their machine (T8, SAFETY rule 10).
The same workflow runs on a GitHub-hosted runner as the fallback when nobody's machine is online; which token that fallback may use is
still open, so `hosted` is refused until it is decided (OQ1).

Not run against a real repository yet: written from the GitHub REST and runner docs."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

WORKFLOW = ".github/workflows/factory-worker.yml"
Run = Callable[[list[str]], tuple[int, str]]


def label(login: str) -> str:
    """The runner label that sends a job to one person's machine."""
    return "factory-" + re.sub(r"[^a-z0-9-]", "-", login.lower()).strip("-")[:40]


def workflow_yaml() -> str:
    """The worker workflow a repo needs once. Its only job runs the factory job named in the dispatch, on the runner it names."""
    return """# Written by the software factory. A person's twin runs one factory job here, on that person's own machine.
name: factory-worker
on:
  workflow_dispatch:
    inputs:
      job:
        description: factory coordinator job id
        required: true
      runner:
        description: runner label (factory-<person>)
        required: true
permissions:
  contents: read
concurrency:
  group: factory-${{ inputs.job }}
jobs:
  work:
    runs-on: [self-hosted, "${{ inputs.runner }}"]
    timeout-minutes: 240
    steps:
      - name: Run the factory job
        run: factory work --job "${{ inputs.job }}"
"""


class Hub:
    """The coordinator's side: mint a one-job runner and dispatch the worker workflow, with the hub's GitHub identity (`gh`)."""

    def __init__(self, run: Run, repo: str, ref: str = "main"):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ValueError(f"repo must be owner/name, not {repo!r}")
        self.run, self.repo, self.ref = run, repo, ref

    def _gh(self, *args: str) -> dict:
        rc, out = self.run(["gh", "api", *args])
        if rc != 0:
            raise RuntimeError(f"gh api {args[-1] if args else ''} failed: {out.strip()[-300:]}")
        return json.loads(out) if out.strip() else {}

    def jit(self, login: str, job_id: str) -> str:
        """A just-in-time runner for this one job on this person's machine; returns the encoded config the runner starts with."""
        out = self._gh("-X", "POST", f"repos/{self.repo}/actions/runners/generate-jitconfig",
                       "-f", f"name=factory-{job_id}", "-F", "runner_group_id=1", "-f", "work_folder=_work",
                       "-f", "labels[]=self-hosted", "-f", f"labels[]={label(login)}")  # fmt: skip
        if not out.get("encoded_jit_config"):
            raise RuntimeError("GitHub returned no runner config")
        self._gh("-X", "POST", f"repos/{self.repo}/actions/workflows/{Path(WORKFLOW).name}/dispatches",
                 "-f", f"ref={self.ref}", "-f", f"inputs[job]={job_id}", "-f", f"inputs[runner]={label(login)}")  # fmt: skip
        return out["encoded_jit_config"]

    def hosted(self, login: str, job_id: str) -> str:
        raise PermissionError("the GitHub-hosted fallback is off until its token is decided (OQ1)")


def run_once(encoded: str, runner_home: str | Path, spawn=subprocess.run, timeout_s: int = 4 * 3600) -> int:
    """Start one just-in-time runner from a fresh copy of the runner install, wait for its one job, delete the copy. GitHub's guidance:
    never reuse the environment of a JIT runner. The config goes on run.sh's command line, as GitHub documents; it is single-use and
    expires on its own."""
    home = Path(runner_home)
    if not (home / "run.sh").exists():
        raise FileNotFoundError(f"no GitHub Actions runner at {home} (download it from the repo's Settings > Actions > Runners)")
    work = Path(tempfile.mkdtemp(prefix="factory-runner-"))
    try:
        shutil.copytree(
            home, work / "runner", symlinks=True, ignore=shutil.ignore_patterns("_work", "_diag", ".runner", ".credentials*")
        )
        return spawn(
            [str(work / "runner" / "run.sh"), "--jitconfig", encoded], cwd=work / "runner", timeout=timeout_s, check=False
        ).returncode
    finally:
        shutil.rmtree(work, ignore_errors=True)
