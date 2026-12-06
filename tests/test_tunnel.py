import io

from softwarefactory import tunnel


class Proc:
    def __init__(self, calls, argv, env):
        calls.append((argv, env))

    def wait(self):
        return 1


def test_no_token_runs_nothing():
    assert tunnel.start({}) is None


def test_restarts_with_backoff_and_token_only_in_env():
    calls, sleeps = [], []
    t = tunnel.start(
        {"FACTORY_TUNNEL_TOKEN": " tok "},
        spawn=lambda a, env, **kw: Proc(calls, a, env),
        sleep=sleeps.append,
        log=io.StringIO(),
        max_runs=3,
    )
    t.join(5)
    assert len(calls) == 3 and sleeps == [4.0, 8.0, 16.0]
    assert all("tok" not in " ".join(a) and e["TUNNEL_TOKEN"] == "tok" for a, e in calls)
