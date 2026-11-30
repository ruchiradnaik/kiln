import subprocess

import pytest

from softwarefactory import config
from softwarefactory.actors import human
from softwarefactory.audit import AuditLog
from softwarefactory.claims import ClaimTable
from softwarefactory.pipeline import Deps
from softwarefactory.tasks import TaskStore
from softwarefactory.triggers import Trigger
from softwarefactory.worktrees import Worktrees


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "app").mkdir(parents=True)
    (r / "tests").mkdir()
    (r / "app" / "users.py").write_text("def get(i):\n    return {'id': i}\n")
    (r / "tests" / "test_users.py").write_text("from app.users import get\n\n\ndef test_get():\n    assert get(1)['id'] == 1\n")
    git(r, "init", "-q", "-b", "main")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@t")
    return r


@pytest.fixture
def cfg(tmp_path, repo):
    (tmp_path / "factory.toml").write_text('repo = "repo"\ntriggerers = ["ruchir"]\nmax_rework_rounds = 2\n')
    return config.load(tmp_path / "factory.toml")


class Chat:
    def __init__(self):
        self.posts = []

    def post(self, task, text):
        self.posts.append(text)


class Pub:
    def __init__(self):
        self.opened = []

    def open_draft_pr(self, task, title, body):
        self.opened.append((title, body))
        return "https://example.test/pr/1"


@pytest.fixture
def deps(cfg):
    audit = AuditLog(cfg.state_dir / "audit.jsonl")
    return Deps(
        cfg=cfg,
        store=TaskStore(cfg.state_dir / "tasks", audit),
        audit=audit,
        claims=ClaimTable(cfg.state_dir / "claims.json"),
        worktrees=Worktrees(cfg.repo, cfg.state_dir / "wt"),
        agents=lambda role: None,
        notify=Chat(),
        publisher=Pub(),
        run=lambda argv, cwd: (0, ""),
    )


def chat_trigger(text="fix the 500 on GET /users/{id}", who="ruchir", key="slack:C1:t1"):
    return Trigger("chat", key, text, human(who), "C1/t1")
