"""JIT self-hosted runners as the worker transport: the hub mints a one-job runner labelled for one person and dispatches the worker
workflow to it; the machine runs it from a fresh copy and deletes it; the hosted fallback stays off until its token is decided."""

import json

import pytest
from test_coordinator import NOW, trig

from kiln import runners, worker
from kiln.coordinator import Coordinator, Refused


def gh_fake(calls, jit="ENC"):
    def run(argv):
        calls.append(argv)
        return 0, json.dumps({"encoded_jit_config": jit, "runner": {"id": 7}}) if "generate-jitconfig" in argv[4] else ""

    return run


def test_the_hub_mints_a_one_job_runner_for_one_person_and_dispatches_the_workflow():
    calls = []
    assert runners.Hub(gh_fake(calls), "o/r").jit("Ana@x.io", "j1") == "ENC"
    mint, dispatch = calls
    assert mint[4] == "repos/o/r/actions/runners/generate-jitconfig" and "labels[]=kiln-ana-x-io" in mint
    assert dispatch[4] == "repos/o/r/actions/workflows/kiln-worker.yml/dispatches"
    assert "inputs[job]=j1" in dispatch and "inputs[runner]=kiln-ana-x-io" in dispatch
    with pytest.raises(RuntimeError):
        runners.Hub(lambda argv: (0, "{}"), "o/r").jit("a", "j")
    with pytest.raises(ValueError):
        runners.Hub(gh_fake([]), "not a repo")


def test_the_workflow_runs_on_the_persons_runner_or_hosted_with_that_persons_own_secret():
    y = runners.workflow_yaml()
    assert (
        """fromJSON(format('["self-hosted","{0}"]', inputs.runner))""" in y and "'ubuntu-latest'" in y and "contents: read" in y
    )
    assert "secrets[format('FACTORY_CLAUDE_TOKEN_{0}', inputs.owner)]" in y and 'kiln work --job "${{ inputs.job }}"' in y
    assert runners.secret_names("ana@x.io") == ("FACTORY_CLAUDE_TOKEN_ANA_X_IO", "FACTORY_WORKER_TOKEN_ANA_X_IO")


def test_tokens_are_stored_on_stdin_never_on_the_command_line():
    calls = []
    names = runners.store_tokens(lambda argv, v: calls.append((argv, v)) or (0, ""), "o/r", "ana@x.io", "tok-claude-1", "wt-1")
    assert names == ["FACTORY_CLAUDE_TOKEN_ANA_X_IO", "FACTORY_WORKER_TOKEN_ANA_X_IO"]
    assert all(v not in " ".join(argv) for argv, v in calls) and calls[0][0][:3] == ["gh", "secret", "set"]
    with pytest.raises(ValueError):
        runners.store_tokens(lambda argv, v: (0, ""), "o/r", "ana", "", "wt")


def incident(key="incident:api:/x:abc"):
    from kiln.actors import FACTORY
    from kiln.triggers import Trigger

    return Trigger("incident", key, "3 500s on /x", FACTORY, "C1/ops", "api")


def secrets_gh(calls, stored):
    def run(argv):
        calls.append(argv)
        if "actions/secrets/" in argv[2]:
            return (0, "{}") if argv[2].rsplit("/", 1)[1] in stored else (1, "Not Found")
        return 0, ""

    return run


def test_an_incident_goes_hosted_only_when_its_owners_machine_is_offline_and_a_token_is_stored(tmp_path):
    NOW[0] = 1000.0
    calls = []
    hub = runners.Hub(secrets_gh(calls, {"FACTORY_CLAUDE_TOKEN_A_X_IO", "FACTORY_WORKER_TOKEN_A_X_IO"}), "o/r")
    co = Coordinator(tmp_path, {"tok-a": "a@x.io"}, lambda *a: None, lambda: NOW[0], hub=hub)
    co.lease("a@x.io")  # a's machine asked for work just now
    j = co.enqueue("a@x.io", "start", incident())
    NOW[0] += 600
    assert co.fallback(900) == []  # not quiet long enough
    assert co.lease("a@x.io")["id"] == j  # the machine is alive: it takes the incident itself
    co.complete("a@x.io", j)
    chat = co.enqueue("a@x.io", "start", trig("k:chat"))
    k = co.enqueue("a@x.io", "start", incident("incident:api:/y:def"))
    NOW[0] += 2000  # the machine went quiet
    assert co.fallback(900) == [f"{k}: hosted run for a@x.io"]
    assert "inputs[runner]=github-hosted" in calls[-1] and "inputs[owner]=A_X_IO" in calls[-1]
    assert co.job("a@x.io", k)["data"]["hosted"] and any(e["event"] == "runner.hosted" for e in co.audit.read())
    assert co.fallback(900) == [] and chat  # a chat job is never sent to a hosted runner


def test_no_stored_token_means_the_incident_waits_for_a_machine_and_is_not_retried(tmp_path):
    NOW[0] = 1000.0
    calls = []
    co = Coordinator(
        tmp_path, {"tok-b": "b@x.io"}, lambda *a: None, lambda: NOW[0], hub=runners.Hub(secrets_gh(calls, set()), "o/r")
    )
    j = co.enqueue("b@x.io", "start", incident())
    NOW[0] += 2000
    assert co.fallback(900) == [f"{j}: waits for a machine (PermissionError)"]
    n = len(calls)
    assert co.fallback(900) == [] and len(calls) == n
    assert co.lease("b@x.io")["id"] == j  # the owner's machine picks it up when it is back


def test_a_hosted_run_completes_its_own_job(tmp_path):
    NOW[0] = 1000.0
    hub = runners.Hub(secrets_gh([], {"FACTORY_CLAUDE_TOKEN_A_X_IO", "FACTORY_WORKER_TOKEN_A_X_IO"}), "o/r")
    co = Coordinator(tmp_path, {"tok-a": "a@x.io"}, lambda *a: None, lambda: NOW[0], hub=hub)
    j = co.enqueue("a@x.io", "start", incident())
    NOW[0] += 2000
    co.fallback(900)
    assert worker.work(local(co), j, lambda repo: type("P", (), {"start": lambda self, t: object()})()) == 0
    assert co.lease("a@x.io") is None  # done, never offered again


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


def test_a_hosted_run_installs_this_release_from_github_not_pypi():
    from kiln import SOURCE, __version__

    assert f'pip install "{SOURCE}"' in runners.workflow_yaml() and SOURCE.endswith(f"/kiln@v{__version__}")
