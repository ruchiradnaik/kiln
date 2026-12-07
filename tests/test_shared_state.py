"""Shared state (PLAN_MULTIPLAYER.md M1): two coordinators on one database (two hub processes) and two workers at once keep one job each,
one claim per path and one consistent audit chain; a silent twin's piece is taken over by another twin in its pool."""

import threading

import pytest
from test_coordinator import NOW, task, trig

from softwarefactory import coordinator
from softwarefactory.coordinator import Coordinator


def pair(tmp_path, **kw):
    url = f"sqlite:///{tmp_path / 'hub.db'}"
    tokens = {"tok-a": "a@x.io", "tok-b": "b@x.io"}
    return [Coordinator(tmp_path / n, tokens, lambda *a: None, lambda: NOW[0], db_url=url, **kw) for n in ("one", "two")]


@pytest.fixture(autouse=True)
def clock():
    NOW[0] = 1000.0


def test_two_workers_on_two_machines_run_two_tasks_at_once_with_one_audit_chain(tmp_path):
    one, two = pair(tmp_path)
    ja = one.enqueue("a@x.io", "start", trig("k:a", "a@x.io"))
    jb = two.enqueue("b@x.io", "start", trig("k:b", "b@x.io"))
    got = {}

    def work(co, who, job, key, tid):
        assert co.lease(who)["id"] == job
        co.save_task(who, job, task(key, tid))
        for i in range(20):
            co.audit_append(who, job, "step", tid, {"kind": "human", "id": who}, 0.0, {"i": i})
        got[who] = co.claim(who, job, "api", tid, [f"app/{tid}.py"])
        co.complete(who, job)

    threads = [
        threading.Thread(target=work, args=a) for a in ((one, "a@x.io", ja, "k:a", "ta"), (two, "b@x.io", jb, "k:b", "tb"))
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert got == {"a@x.io": {"ok": True}, "b@x.io": {"ok": True}}
    assert one.audit.verify() == (True, "ok") and len([r for r in two.audit.read() if r["event"] == "step"]) == 40
    assert {t["id"] for t in two.all_tasks()} == {"ta", "tb"}


def test_a_path_is_claimed_once_across_coordinators(tmp_path):
    one, two = pair(tmp_path)
    ja, jb = one.enqueue("a@x.io", "start", trig("k:a")), one.enqueue("b@x.io", "start", trig("k:b", "b@x.io"))
    one.lease("a@x.io"), two.lease("b@x.io")
    assert one.claim("a@x.io", ja, "api", "ta", ["app/x.py"]) == {"ok": True}
    assert two.claim("b@x.io", jb, "api", "tb", ["app/"]) == {"ok": False, "other": "ta", "path": "app/"}
    assert two.claim("b@x.io", jb, "web", "tb", ["app/"]) == {"ok": True}  # another repo


def test_a_job_is_leased_once_even_when_both_coordinators_ask(tmp_path):
    one, two = pair(tmp_path, parallel=2)
    one.enqueue("a@x.io", "start", trig("k:1"))
    one.enqueue("a@x.io", "start", trig("k:2"))
    one.enqueue("a@x.io", "start", trig("k:3"))
    leased = [one.lease("a@x.io"), two.lease("a@x.io"), one.lease("a@x.io")]
    assert len({j["id"] for j in leased[:2]}) == 2 and leased[2] is None  # two at once, then the person's cap


def test_a_silent_twins_piece_is_taken_over_by_another_twin_in_its_pool(tmp_path):
    one, two = pair(tmp_path)
    j = one.enqueue("a@x.io", "piece", trig("k:f#1"), pool=["b@x.io"])
    assert one.lease("a@x.io")["id"] == j and two.lease("b@x.io") is None  # a is alive
    NOW[0] += coordinator.LEASE_S + 1
    got = two.lease("b@x.io")
    assert got["id"] == j and got["assignee"] == "b@x.io"
    assert one.audit.read()[-1]["event"] == "job.takeover" and one.audit.read()[-1]["data"]["frm"] == "a@x.io"
    with pytest.raises(coordinator.Refused):
        one.heartbeat("a@x.io", j)  # the old worker comes back: the job is not its any more
    k = one.enqueue("a@x.io", "start", trig("k:solo"))
    one.lease("a@x.io")
    NOW[0] += coordinator.LEASE_S + 1
    assert two.lease("b@x.io")["id"] == j  # b's own piece again; a's solo job is never b's
    assert one.lease("a@x.io")["id"] == k
