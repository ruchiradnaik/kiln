"""JIT self-hosted runners as the worker transport: the hub mints a one-job runner labelled for one person and dispatches the worker
workflow to it; the machine runs it from a fresh copy and deletes it; the hosted fallback stays off until its token is decided."""

import json

import pytest
from test_coordinator import NOW, trig

from softwarefactory import runners, worker
from softwarefactory.coordinator import Coordinator, Refused


def gh_fake(calls, jit="ENC"):
    def run(argv):
        calls.append(argv)
        return 0, json.dumps({"encoded_jit_config": jit, "runner": {"id": 7}}) if "generate-jitconfig" in argv[4] else ""

    return run


def test_the_hub_mints_a_one_job_runner_for_one_person_and_dispatches_the_workflow():
    calls = []
    assert runners.Hub(gh_fake(calls), "o/r").jit("Ana@x.io", "j1") == "ENC"
    mint, dispatch = calls
    assert mint[4] == "repos/o/r/actions/runners/generate-jitconfig" and "labels[]=factory-ana-x-io" in mint
    assert dispatch[4] == "repos/o/r/actions/workflows/factory-worker.yml/dispatches"
    assert "inputs[job]=j1" in dispatch and "inputs[runner]=factory-ana-x-io" in dispatch
    with pytest.raises(RuntimeError):
        runners.Hub(lambda argv: (0, "{}"), "o/r").jit("a", "j")
    with pytest.raises(ValueError):
        runners.Hub(gh_fake([]), "not a repo")
    with pytest.raises(PermissionError, match="OQ1"):
        runners.Hub(gh_fake([]), "o/r").hosted("a", "j")


def test_the_workflow_runs_only_on_the_named_persons_runner_with_read_only_contents():
    y = runners.workflow_yaml()
    assert (
        'runs-on: [self-hosted, "${{ inputs.runner }}"]' in y
        and "contents: read" in y
        and 'factory work --job "${{ inputs.job }}"' in y
    )


def test_a_runner_starts_from_a_fresh_copy_that_is_deleted_after(tmp_path):
    home = tmp_path / "actions-runner"
    (home / "_work").mkdir(parents=True)
    (home / "run.sh").write_text("#!/bin/sh\n")
    (home / ".credentials").write_text("old")
    seen = {}

    def spawn(argv, cwd, timeout, check):
        seen["argv"], seen["files"] = argv, sorted(p.name for p in cwd.iterdir())
        return type("P", (), {"returncode": 0})()

    assert runners.run_once("ENC", home, spawn) == 0
    assert seen["argv"][1:] == ["--jitconfig", "ENC"] and seen["files"] == ["run.sh"]  # no old work dir, no old credentials
    assert not __import__("pathlib").Path(seen["argv"][0]).parent.exists()
    with pytest.raises(FileNotFoundError):
        runners.run_once("ENC", tmp_path / "missing")


@pytest.fixture
def co(tmp_path):
    NOW[0] = 1000.0
    calls = []
    c = Coordinator(tmp_path, {"tok-a": "a@x.io"}, lambda *a: None, lambda: NOW[0], hub=runners.Hub(gh_fake(calls), "o/r"))
    c.calls = calls
    return c


def local(co, who="a@x.io"):
    return worker.Client("", "", post=lambda op, b: {
        "lease": lambda: co.lease(who), "job": lambda: co.job(who, b["job"]), "runner": lambda: co.runner(who, b["job"]),
        "heartbeat": lambda: co.heartbeat(who, b["job"]), "complete": lambda: co.complete(who, b["job"], b.get("ok", True)),
    }[op]())  # fmt: skip


def test_the_machine_leases_runs_on_a_runner_and_completes(co):
    j = co.enqueue("a@x.io", "start", trig())
    started = []
    assert worker.serve_once(local(co), lambda enc: started.append(enc) or 0) == f"job {j}: done"
    assert started == ["ENC"] and any(e["event"] == "runner.jit" for e in co.audit.read())
    assert worker.serve_once(local(co), lambda enc: 0) == "idle"
    k = co.enqueue("a@x.io", "start", trig("k:2"))
    assert worker.serve_once(local(co), lambda enc: 3) == f"job {k}: failed (3)"


def test_a_runner_only_for_a_job_you_hold(co):
    j = co.enqueue("a@x.io", "start", trig())
    with pytest.raises(Refused):
        co.runner("a@x.io", j)  # not leased yet
    co.hub = None
    co.lease("a@x.io")
    with pytest.raises(Refused, match="no GitHub runner hub"):
        co.runner("a@x.io", j)


def test_work_inside_the_runner_runs_the_jobs_trigger_through_the_pipeline(co):
    j = co.enqueue("a@x.io", "start", trig())
    co.lease("a@x.io")
    got = []
    assert worker.work(local(co), j, lambda repo: type("P", (), {"start": lambda self, t: got.append(t) or object()})()) == 0
    assert got[0].key == "slack:C1:1.1" and got[0].repo == "api" and got[0].actor.id == "a@x.io"
