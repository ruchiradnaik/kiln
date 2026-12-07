"""GitHub Actions runners as the worker transport. A job a person's twin must do (a task, a multiplayer piece) runs as one GitHub
Actions job on a just-in-time self-hosted runner on that person's machine:

    machine: lease a job from the coordinator -> ask it for a runner
    hub:     POST /repos/{o}/{r}/actions/runners/generate-jitconfig (one job, then GitHub removes it), dispatch the worker workflow
             with `runs-on: factory-<person>` and the job id
    machine: start the runner from a fresh copy of the runner install with `run.sh --jitconfig`; it takes the one job, runs
             `factory work --job <id>` (OrbStack sandbox, the person's own Claude sign-in), and exits; the copy is deleted

GitHub gives every job its log, its UI and its run record; the person's token and the code stay on their machine (T8, SAFETY rule 10).
The same workflow runs on a GitHub-hosted runner as the fallback when the owner's machine is offline (OQ1, decided 2026-12-07): only for
incidents, and only with the incident owner's own Claude token, which that person stored as a repo secret themselves (`factory
hosted-token`). No secret, no fallback: the incident waits for a machine.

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


HOSTED = "github-hosted"  # the runner input that sends a job to GitHub's own machines


def secret_names(login: str) -> tuple[str, str]:
    """The repo secrets a person stores for the hosted fallback: their Claude token and their worker token."""
    slug = re.sub(r"\W", "_", login).upper().strip("_")[:60]
    return f"FACTORY_CLAUDE_TOKEN_{slug}", f"FACTORY_WORKER_TOKEN_{slug}"


def workflow_yaml() -> str:
    """The worker workflow a repo needs once. Its only job runs the factory job named in the dispatch: on the person's own runner, or on
    a GitHub-hosted runner with that person's own stored token (the incident fallback). Secrets are picked by the owner input."""
    return """# Written by the software factory. A person's twin runs one factory job here: on that person's own machine, or, for an incident
# while their machine is offline, on a GitHub-hosted runner with the token that person stored themselves (factory hosted-token).
name: factory-worker
on:
  workflow_dispatch:
    inputs:
      job:
        description: factory coordinator job id
        required: true
      runner:
        description: runner label (factory-<person>), or github-hosted
        required: true
      owner:
        description: secret suffix of the person whose token a hosted run uses
        required: false
        default: ""
permissions:
  contents: read
concurrency:
  group: factory-${{ inputs.job }}
jobs:
  work:
    runs-on: ${{ inputs.runner == 'github-hosted' && 'ubuntu-latest' || fromJSON(format('["self-hosted","{0}"]', inputs.runner)) }}
    timeout-minutes: 240
    env:
      HOSTED: ${{ inputs.runner == 'github-hosted' }}
    steps:
      - if: env.HOSTED == 'true'
        uses: actions/checkout@v4
      - if: env.HOSTED == 'true'
        uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - if: env.HOSTED == 'true'
        run: pip install softwarefactory && factory sandbox-build
      - name: Run the factory job
        env:
          CLAUDE_CODE_OAUTH_TOKEN: ${{ env.HOSTED == 'true' && secrets[format('FACTORY_CLAUDE_TOKEN_{0}', inputs.owner)] || '' }}
          FACTORY_WORKER_TOKEN: ${{ env.HOSTED == 'true' && secrets[format('FACTORY_WORKER_TOKEN_{0}', inputs.owner)] || '' }}
          FACTORY_COORDINATOR_URL: ${{ vars.FACTORY_COORDINATOR_URL }}
          FACTORY_CONFIG: ${{ env.HOSTED == 'true' && '.factory/factory.toml' || '' }}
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

    def hosted(self, login: str, job_id: str) -> None:
        """Dispatch the job to a GitHub-hosted runner with this person's own stored token. Refused when they never stored one."""
        claude, worker = secret_names(login)
        for name in (claude, worker):
            rc, _ = self.run(["gh", "api", f"repos/{self.repo}/actions/secrets/{name}"])
            if rc != 0:
                raise PermissionError(f"{login} has not stored a token for the hosted fallback (factory hosted-token)")
        self._gh("-X", "POST", f"repos/{self.repo}/actions/workflows/{Path(WORKFLOW).name}/dispatches",
                 "-f", f"ref={self.ref}", "-f", f"inputs[job]={job_id}", "-f", f"inputs[runner]={HOSTED}",
                 "-f", f"inputs[owner]={claude.removeprefix('FACTORY_CLAUDE_TOKEN_')}")  # fmt: skip


def store_tokens(
    run_stdin: Callable[[list[str], str], tuple[int, str]], repo: str, login: str, claude_token: str, worker_token: str
) -> list[str]:
    """On the person's own machine, with their consent: their Claude token and worker token become repo secrets for the hosted
    fallback. The values go to `gh secret set` on stdin, never on the command line."""
    names = secret_names(login)
    for name, value in zip(names, (claude_token, worker_token), strict=True):
        if not value.strip():
            raise ValueError(f"no value for {name}")
        rc, out = run_stdin(["gh", "secret", "set", name, "--repo", repo], value.strip())
        if rc != 0:
            raise RuntimeError(f"gh secret set {name} failed: {out.strip()[-200:]}")
    return list(names)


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
