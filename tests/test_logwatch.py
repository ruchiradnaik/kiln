"""The log watcher (self-healing intake): failures are read from OTel, JSON and plain logs, grouped by shape, and an incident task opens
only when a shape crosses its threshold, once per cooldown and within the hourly cap, with tokens redacted from the quoted lines."""

import json
from types import SimpleNamespace

import pytest
from test_pipeline import agents

from kiln import config, logwatch, wiring
from kiln.actors import FACTORY
from kiln.config import LogSource
from kiln.pipeline import Pipeline

NOW = [1000.0]


CLOCK = iter(
    range(1_796_000_000_000_000_000, 1_797_000_000_000_000_000, 1_000_000)
)  # every record its own time, as in a real log


def otel(route="/items/{item_id}", status=500, body="TypeError: 'NoneType' object is not subscriptable", sev=17, svc="demo-api"):
    rec = {"timeUnixNano": str(next(CLOCK)), "severityNumber": sev, "body": {"stringValue": body},
           "attributes": [{"key": "http.route", "value": {"stringValue": route}}, {"key": "http.response.status_code", "value": {"intValue": status}}]}  # fmt: skip
    return json.dumps({"resourceLogs": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": svc}}]},
                                         "scopeLogs": [{"logRecords": [rec]}]}]})  # fmt: skip


def test_failures_are_read_from_otel_json_and_plain_text():
    assert logwatch.parse(otel(status=200, sev=9, body="ok")) == []
    (r,) = logwatch.parse(otel())
    assert (r.service, r.route, r.status, r.exception) == ("demo-api", "/items/{item_id}", 500, "TypeError")
    (j,) = logwatch.parse(json.dumps({"level": "error", "msg": "db timeout", "path": "/reports/7", "status": 503}), "api")
    assert (j.service, j.route, j.status) == ("api", "/reports/7", 503)
    assert logwatch.parse(json.dumps({"level": "info", "msg": "fine"})) == []
    assert logwatch.parse("2026-12-07 10:00 ERROR KeyError: 'email' in signup")[0].exception == "KeyError"
    assert logwatch.parse("GET /health 200") == []


def test_the_same_failure_with_different_ids_is_one_shape_and_another_route_is_another():
    a, b = logwatch.parse(otel(body="user 41 not found")), logwatch.parse(otel(body="user 9917 not found"))
    assert logwatch.shape(a[0]) == logwatch.shape(b[0])
    assert logwatch.shape(a[0]) != logwatch.shape(logwatch.parse(otel(route="/users"))[0])


@pytest.fixture
def watch(tmp_path):
    NOW[0] = 1000.0
    log = tmp_path / "app.jsonl"
    log.write_text("")
    src = LogSource(str(log), repo="", service="demo-api", threshold=3, window_s=300)
    make = lambda **kw: logwatch.LogWatch((src,), tmp_path / "state.json", clock=lambda: NOW[0], **kw)  # noqa: E731
    return log, make


def write(log, *lines):
    with open(log, "a") as f:
        f.write("".join(x + "\n" for x in lines))


def test_an_incident_opens_at_the_threshold_once_per_cooldown(watch):
    log, make = watch
    w = make()
    write(log, otel(), otel())
    assert w.poll()[0] == []  # two is below the threshold
    write(log, otel(body="TypeError: token ghp_abcdefghijklmnopqrstuvwxyz0123456789 leaked"))
    (inc,), _ = w.poll()
    t = inc.trigger("C1/ops", 300)
    assert t.source == "incident" and t.actor == FACTORY and t.thread == "C1/ops"
    assert t.text.startswith("3 500s on /items/{item_id} in demo-api in the last 5 min: TypeError") and "ghp_" not in t.text
    write(log, otel(), otel(), otel())
    due, notes = w.poll()
    assert due == [] and "still happening" in notes[0]
    NOW[0] += 3601
    write(log, otel(), otel(), otel())
    assert len(w.poll()[0]) == 1  # after the cooldown it may open again


def test_old_failures_fall_out_of_the_window(watch):
    log, make = watch
    w = make()
    write(log, otel(), otel())
    w.poll()
    NOW[0] += 301
    write(log, otel())
    assert w.poll()[0] == []


def test_the_hourly_cap_holds_back_a_flood_of_different_incidents(watch):
    log, make = watch
    w = make(max_per_hour=2)
    write(log, *[otel(route=f"/r{i}") for i in range(3) for _ in range(3)])
    due, notes = w.poll()
    assert len(due) == 2 and "held back" in notes[0]


def test_offsets_survive_a_restart_and_rotation_starts_over(watch, tmp_path):
    log, make = watch
    write(log, otel(), otel())
    make().poll()
    w = make()  # restarted: the two old lines are not read again
    write(log, otel())
    assert w.poll()[0] == []
    log.unlink()
    write(log, otel(), otel(), otel())  # rotated: a new file is read from its start
    assert len(w.poll()[0]) == 1


def test_a_new_file_with_the_old_ones_inode_and_size_is_still_read(tmp_path):
    """ext4 reuses a deleted file's inode: same inode, same size, new lines. Rewriting in place gives the same on any file system."""
    f = tmp_path / "app.log"
    f.write_text("2026-12-08T10:00:00 ERROR one\n")
    t = logwatch.Tailer(f)
    assert t.read() == ["2026-12-08T10:00:00 ERROR one"]
    f.write_text("2026-12-08T10:05:00 ERROR two\n")  # same length, same inode
    assert t.read() == ["2026-12-08T10:05:00 ERROR two"]
    assert t.read() == []  # and read once


def test_a_partial_line_waits_for_its_end(tmp_path):
    f = tmp_path / "x.log"
    f.write_text("ERROR one\nERR")
    t = logwatch.Tailer(f)
    assert t.read() == ["ERROR one"]
    with open(f, "a") as h:
        h.write("OR two\n")
    assert t.read() == ["ERROR two"]


def test_serve_ticks_open_the_incident_as_a_task_with_the_incident_skill(deps, watch):
    log, make = watch
    ag = agents()
    deps.agents = lambda role: ag[role]
    pl = Pipeline(deps)
    write(log, otel(), otel(), otel())
    out = wiring.tick(deps.cfg, SimpleNamespace(ops=lambda n: f"C1/{n}"), deps.store, deps.audit, lambda name: pl,
                      run=lambda a, c: (1, ""), watch=make())  # fmt: skip
    assert out[-1].startswith("incident opened: incident:demo-api:/items/{item_id}:")
    (t,) = deps.store.all()
    assert t.trigger["source"] == "incident" and t.trigger["thread"] == "C1/incident" and t.pr_url
    assert "Never touch deployment" in ag["implement"].calls[0]["prompt"]  # the incident skill rides along
    assert any(e["event"] == "incident.opened" for e in deps.audit.read())


def test_log_sources_come_from_the_config(tmp_path):
    (tmp_path / "r" / ".git").mkdir(parents=True)
    (tmp_path / "f.toml").write_text(
        'repo = "r"\n[[logs]]\npath = "logs/api.jsonl"\nservice = "api"\nthreshold = 5\n[incidents]\nmax_per_hour = 1\n'
    )
    c = config.load(tmp_path / "f.toml")
    assert c.logs[0].path == str(tmp_path / "logs" / "api.jsonl") and c.logs[0].threshold == 5 and c.incidents_per_hour == 1
    (tmp_path / "g.toml").write_text('repo = "r"\n[[logs]]\npath = "x"\nrepo = "nope"\n')
    with pytest.raises(config.ConfigError, match="not a"):
        config.load(tmp_path / "g.toml")
