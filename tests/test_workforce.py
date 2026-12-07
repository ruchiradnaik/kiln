"""The multiplayer workforce (PLAN_MULTIPLAYER.md M2-M4) on a real git repo: contract first, disjoint claims, checkpoints merged as the
twins go, change requests to the owner, the revert safety net, and one combined review that ends in one PR with every person a co-author."""

import json

import pytest
from conftest import git

from softwarefactory import workforce
from softwarefactory.actors import Actor, HumanOnly, human
from softwarefactory.coordinator import Coordinator, Refused
from softwarefactory.review import Review, ReviewFinding
from softwarefactory.twins import parse_codeowners

SPLIT = json.dumps({
    "contract": [{"path": "app/contracts.py", "content": "def export_csv(rows: list[dict]) -> str:\n    raise NotImplementedError\n"}],
    "pieces": [
        {"title": "csv writer", "request": "Implement export_csv in app/csv_out.py.", "paths": ["app/csv_out.py", "tests/test_csv_out.py"]},
        {"title": "export route", "request": "Add GET /users.csv in app/routes_csv.py.", "paths": ["app/routes_csv.py"]},
    ],
})  # fmt: skip


def variant(**change):
    d = json.loads(SPLIT)
    for i, paths in change.items():
        d["pieces"][int(i[1:])]["paths"] = paths
    return json.dumps(d)


def test_a_split_is_checked_not_trusted():
    s = workforce.parse_split(SPLIT)
    assert s and len(s.pieces) == 2 and list(s.contract) == ["app/contracts.py"]
    assert workforce.parse_split(variant(p1=["app/csv_out.py"])) is None  # two pieces, one file
    assert workforce.parse_split(variant(p1=["app/contracts.py"])) is None  # a piece owning the contract
    assert workforce.parse_split(variant(p1=["uv.lock"])) is None  # generated files are nobody's
    assert workforce.parse_split(variant(p1=["../etc/passwd"])) is None
    assert workforce.parse_split('{"contract": [], "pieces": []}') is None and workforce.parse_split("nope") is None


def test_assignment_follows_ownership_and_pulls_in_nobody_extra():
    s = workforce.parse_split(SPLIT)
    owners = parse_codeowners("app/csv_out.py @ana\n")
    assert workforce.assign(s.pieces, ["ben", "cy"], owners, {"ana", "ben", "cy"}) == ["ana", "ben"]  # cy is never pulled in
    with pytest.raises(Refused):
        workforce.assign(s.pieces, ["dan"], [], {"ana"})


@pytest.fixture
def wf(tmp_path, repo):
    said = []
    co = Coordinator(tmp_path / "hub", {"ta": "ana", "tb": "ben"}, lambda *a: None)
    w = workforce.Workforce(co, repo, "main", lambda thread, text: said.append(text))
    w.said = said
    return w


def commit(repo, name, files, base="factory/csv-export"):
    """A twin's checkpoint: a commit on its own branch, cut from the integration branch."""
    wt = repo.parent / f"wt-{name.replace('/', '-')}"
    if not wt.exists():
        git(repo, "worktree", "add", "-q", "-b", name, str(wt), base)
    else:
        git(wt, "reset", "-q", "--hard", base)
    for p, c in files.items():
        (wt / p).parent.mkdir(parents=True, exist_ok=True)
        (wt / p).write_text(c)
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", name)
    return git(wt, "rev-parse", "HEAD").strip()


@pytest.fixture
def started(wf):
    f = wf.start("slack:C:1", "csv-export", workforce.parse_split(SPLIT), ["ana", "ben"], "C/1", "api")
    return f, wf.co.lease("ana")["id"], wf.co.lease("ben")["id"]


def test_contract_first_then_two_claims_with_no_overlap(wf, repo, started):
    f, _, _ = started
    assert "NotImplementedError" in git(repo, "show", "factory/csv-export:app/contracts.py")
    assert wf.co.held("api") == {"csv-export#contract": ["app/contracts.py"], "csv-export#0": ["app/csv_out.py", "tests/test_csv_out.py"],
                                 "csv-export#1": ["app/routes_csv.py"]}  # fmt: skip
    assert "Split into 2 pieces" in wf.said[0] and any(e["event"] == "contract.recorded" for e in wf.co.audit.read())
    with pytest.raises(HumanOnly):
        wf.change_contract(Actor("twin", "ana"), f["id"], "x")
    wf.change_contract(human("ruchir"), f["id"], "add a delimiter argument")


def test_a_contract_that_does_not_compile_starts_nothing(wf, repo):
    d = json.loads(SPLIT)
    d["contract"][0]["content"] = "def broken(:\n"
    with pytest.raises(Refused, match="does not compile"):
        wf.start("k", "bad", workforce.parse_split(json.dumps(d)), ["ana", "ben"], "C/1")
    assert "factory/bad" not in git(repo, "branch") and wf.co.held("default") == {}


def test_two_twins_build_concurrently_sync_and_trade_a_change_request(wf, repo, started):
    _, ja, jb = started
    a1 = commit(repo, "piece/ana", {"app/csv_out.py": "def export_csv(rows):\n    return ''\n"})
    b1 = commit(repo, "piece/ben", {"app/routes_csv.py": "ROUTE = '/users.csv'\n"})
    wf.checkpoint("ana", ja, a1)
    assert wf.inbox("ben", jb)[0]["kind"] == "sync"  # ben is told to rebase
    head = wf.checkpoint("ben", jb, b1)  # disjoint paths: a clean merge, ben never waited for ana
    assert git(repo, "show", f"{head}:app/routes_csv.py") and git(repo, "show", f"{head}:app/csv_out.py")
    with pytest.raises(Refused, match="outside your piece"):
        wf.checkpoint("ben", jb, commit(repo, "piece/ben2", {"app/csv_out.py": "x = 1\n"}))
    wf.request_change("ben", jb, 0, "Please quote fields that contain commas.")
    (msg,) = [m for m in wf.inbox("ana", ja) if m["kind"] == "change"]
    assert msg["from"] == "ben" and "quote fields" in msg["text"]
    wf.checkpoint("ana", ja, commit(repo, "piece/ana", {"app/csv_out.py": "def export_csv(rows):\n    return 'quoted'\n"}))
    assert not wf.done("ana", ja) and wf.done("ben", jb)  # the owner applied it: no human, no loop


def test_a_file_going_back_to_an_earlier_version_stops_both_twins(wf, repo, started):
    _, ja, jb = started
    wf.checkpoint("ana", ja, commit(repo, "piece/ana", {"app/csv_out.py": "v = 1\n"}))
    wf.checkpoint("ana", ja, commit(repo, "piece/ana", {"app/csv_out.py": "v = 2\n"}))
    with pytest.raises(workforce.Halted, match="earlier version"):
        wf.checkpoint("ana", ja, commit(repo, "piece/ana", {"app/csv_out.py": "v = 1\n"}))
    assert wf.said[-1].startswith("Stopped both twins")
    with pytest.raises(workforce.Halted):
        wf.inbox("ben", jb)  # nobody carries on until a person decides


def test_shared_files_migrations_and_generated_files(wf, repo, started):
    _, ja, jb = started
    wf.lease_shared("ana", ja, "app/routes.py")
    with pytest.raises(Refused, match="leased to the twin of ana"):
        wf.lease_shared("ben", jb, "app/routes.py")
    wf.checkpoint("ana", ja, commit(repo, "piece/ana", {"app/routes.py": "R = []\n"}))  # holds the lease: allowed
    with pytest.raises(Refused, match="generated"):
        wf.lease_shared("ben", jb, "uv.lock")
    assert [wf.migration_number("api"), wf.migration_number("api"), wf.migration_number("web")] == [1, 2, 1]


def test_integration_routes_findings_to_owners_then_opens_one_pr_with_co_authors(wf, repo, started):
    f, ja, jb = started
    wf.checkpoint("ana", ja, commit(repo, "piece/ana", {"app/csv_out.py": "def export_csv(rows):\n    return ''\n"}))
    wf.checkpoint("ben", jb, commit(repo, "piece/ben", {"app/routes_csv.py": "ROUTE = '/users.csv'\n"}))
    with pytest.raises(Refused, match="not every piece"):
        wf.integrate(f["id"], lambda wt: [], lambda d, wt: Review("approve", ()), lambda *a: "u")
    wf.done("ana", ja)
    wf.done("ben", jb)
    bad = Review("changes", (ReviewFinding("F1", "major", "app/routes_csv.py", "no auth on the route"),))
    reviews, opened = [bad, Review("approve", ())], []
    assert wf.integrate(f["id"], lambda wt: [], lambda d, wt: reviews.pop(0), lambda *a: opened.append(a) or "u") == ""
    rework = wf.co.lease("ben")
    assert rework["data"]["piece"] == 1 and "no auth on the route" in rework["trigger"]["text"] and wf.co.lease("ana") is None
    wf.done("ben", rework["id"])
    url = wf.integrate(f["id"], lambda wt: [], lambda d, wt: reviews.pop(0), lambda *a: opened.append(a) or "https://pr/9",
                       regenerate=(("sh", "-c", "echo lock > uv.lock"),), emails={"ana": "ana@x.io"})  # fmt: skip
    assert url == "https://pr/9" and opened[0][0] == "factory/csv-export"
    log = git(repo, "log", "-1", "--format=%B", "factory/csv-export")
    assert "Co-authored-by: ana <ana@x.io>" in log and "Co-authored-by: ben <ben>" in log
    assert "uv.lock" in git(repo, "show", "--name-only", "--format=", "factory/csv-export~1")  # regenerated once, at integration
    assert wf.said[-1].startswith("One draft PR")


def test_failing_integrated_checks_stop_for_a_person(wf, repo, started):
    f, ja, jb = started
    wf.done("ana", ja)
    wf.done("ben", jb)
    with pytest.raises(workforce.Halted, match="checks failed"):
        wf.integrate(f["id"], lambda wt: ["pytest: 1 failed"], lambda d, wt: None, lambda *a: "u")


def test_a_worker_reaches_its_piece_over_http_and_only_its_own(wf, repo, started):
    import threading
    import urllib.error
    import urllib.request

    from softwarefactory import coordinator

    _, ja, jb = started
    server = coordinator.serve(wf.co, port=0, wf=wf)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(tok, op, body):
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/w/{op}", json.dumps(body).encode(),
                                     {"Authorization": f"Bearer {tok}"})  # fmt: skip
        try:
            with urllib.request.urlopen(req) as r:  # noqa: S310 - local test server
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    try:
        ref = commit(repo, "piece/ana", {"app/csv_out.py": "x = 1\n"})
        assert call("ta", "piece.checkpoint", {"job": ja, "ref": ref})[0] == 200
        assert call("tb", "piece.inbox", {"job": jb})[1]["result"][0]["kind"] == "sync"
        assert call("tb", "piece.checkpoint", {"job": ja, "ref": ref})[0] == 403  # ana's job, ben's token
        assert call("ta", "migration", {"repo": "api"})[1]["result"] == 1
    finally:
        server.shutdown()
