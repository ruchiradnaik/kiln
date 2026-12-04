"""The coordinator: what a worker may and may not do with the shared state."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from softwarefactory import coordinator
from softwarefactory.actors import human
from softwarefactory.coordinator import Coordinator, Refused
from softwarefactory.triggers import Trigger

NOW = [1000.0]


@pytest.fixture
def co(tmp_path):
    NOW[0] = 1000.0
    said = []
    c = Coordinator(tmp_path, {"tok-a": "a@x.io", "tok-b": "b@x.io"}, lambda ch, th, t: said.append((ch, th, t)), lambda: NOW[0])
    c.said = said
    return c


def trig(key="slack:C1:1.1", user="a@x.io"):
    return Trigger("chat", key, "do it", human(user), "C1/1.1", "api")


def task(key="slack:C1:1.1", id="t1", **kw):
    return {"id": id, "trigger": {"source": "chat", "key": key, "actor": "a@x.io", "thread": "C1/1.1"}, "title": "x", **kw}


def test_a_job_goes_only_to_the_assigned_person_one_at_a_time_and_returns_when_the_worker_goes_silent(co):
    j1, j2 = co.enqueue("a@x.io", "start", trig()), co.enqueue("a@x.io", "start", trig("slack:C1:2.2"))
    assert co.lease("b@x.io") is None
    assert co.lease("a@x.io")["id"] == j1 and co.lease("a@x.io") is None  # busy with the first
    NOW[0] += coordinator.LEASE_S + 1  # silent too long: it is offered again
    assert co.lease("a@x.io")["id"] == j1
    co.complete("a@x.io", j1)
    assert co.lease("a@x.io")["id"] == j2
    with pytest.raises(Refused):
        co.complete("b@x.io", j2)  # not b's job
    with pytest.raises(ValueError):
        co.enqueue("a@x.io", "format-disk", trig())


def test_heartbeats_keep_a_lease(co):
    j = co.enqueue("a@x.io", "start", trig())
    co.lease("a@x.io")
    NOW[0] += 100
    co.heartbeat("a@x.io", j)
    NOW[0] += 100
    assert co.lease("a@x.io") is None  # still leased: 200s since lease, 100s since heartbeat


def test_a_worker_saves_only_the_tasks_of_its_own_job(co):
    j = co.enqueue("a@x.io", "start", trig())
    with pytest.raises(Refused):
        co.save_task("a@x.io", j, task())  # not leased yet
    co.lease("a@x.io")
    co.save_task("a@x.io", j, task())
    co.save_task("a@x.io", j, task(key="slack:C1:1.1#2", id="t2"))  # a subtask of the request
    with pytest.raises(Refused):
        co.save_task("a@x.io", j, task(key="slack:C9:9.9", id="t3"))
    with pytest.raises(Refused):
        co.save_task("a@x.io", j, task(key="slack:C1:1.1#3", id="t1"))  # t1 exists under another key
    assert [t["id"] for t in co.all_tasks()] == ["t1", "t2"] and co.get_task("t1")["state"] == "decided"
    with pytest.raises(TypeError):
        co.save_task("a@x.io", j, {**task(), "root": True})


def test_claims_are_shared_between_workers_per_repo(co):
    ja, jb = co.enqueue("a@x.io", "start", trig()), co.enqueue("b@x.io", "start", trig("slack:C1:9.9", "b@x.io"))
    co.lease("a@x.io"), co.lease("b@x.io")
    assert co.claim("a@x.io", ja, "api", "t1", ["src/a.py"]) == {"ok": True}
    assert co.claim("b@x.io", jb, "api", "t2", ["src/a.py"]) == {"ok": False, "other": "t1", "path": "src/a.py"}
    assert co.claim("b@x.io", jb, "web", "t2", ["src/a.py"]) == {"ok": True}  # another repo
    co.release("a@x.io", ja, "api", "t1")
    assert co.claim("b@x.io", jb, "api", "t2", ["src/a.py"])["ok"] and co.held("api") == {"t2": ["src/a.py"]}


def test_audit_is_one_chain_and_a_worker_cannot_pose_as_another_human(co):
    j = co.enqueue("a@x.io", "start", trig())
    co.lease("a@x.io")
    co.audit_append("a@x.io", j, "x.one", "t1", {"kind": "bot", "id": "factory"}, 0.1, {"k": "v"})
    co.audit_append("a@x.io", j, "x.two", "t1", {"kind": "human", "id": "a@x.io"}, 0, {})
    with pytest.raises(Refused):
        co.audit_append("a@x.io", j, "task.state", "t1", {"kind": "human", "id": "boss@x.io"}, 0, {"to": "merged"})
    assert co.audit.verify() == (True, "ok") and len(co.audit.read()) == 2


def test_a_worker_posts_only_into_its_jobs_thread(co):
    j = co.enqueue("a@x.io", "start", trig())
    co.lease("a@x.io")
    co.say("a@x.io", j, "planning")
    assert co.said == [("C1", "1.1", "planning")]
    with pytest.raises(Refused):
        co.say("b@x.io", j, "hi")


def test_the_http_api_needs_a_known_token_and_maps_errors(co):
    server = coordinator.serve(co, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/w/"

    def call(op, body, tok="tok-a"):
        req = urllib.request.Request(base + op, json.dumps(body).encode(), {"Authorization": f"Bearer {tok}"})
        try:
            return 200, json.load(urllib.request.urlopen(req, timeout=5))
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    try:
        co.enqueue("a@x.io", "start", trig())
        assert call("lease", {}, "nope")[0] == 401
        assert call("nothing", {})[0] == 404
        code, out = call("lease", {})
        job = out["result"]["id"]
        assert code == 200 and out["result"]["trigger"]["key"] == "slack:C1:1.1"
        assert call("task.save", {"job": job, "task": task()}) == (200, {"result": None})
        assert call("claim", {"job": job, "repo": "api", "task": "t1", "paths": ["a.py"]})[1] == {"result": {"ok": True}}
        assert call("say", {"job": job, "text": "hi"}, "tok-b")[0] == 403  # b does not hold it
        assert call("task.get", {"id": "missing"})[0] == 400
        assert call("task.save", {"job": job})[0] == 400
    finally:
        server.shutdown()
