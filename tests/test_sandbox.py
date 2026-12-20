"""The extracted sandbox engine: argv hardening, mounts, credential by name, fail-closed behaviour, the egress proxy. No real engine:
every call is recorded by a fake."""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from kiln.sandbox import containers, egress_proxy, runner
from kiln.sandbox.runner import SandboxError, SandboxRunner

KEY = {"CLAUDE_CODE_OAUTH_TOKEN": "sk-secret-value"}


class FakeEngine:
    def __init__(self, result='{"result": "the answer"}', rc=0):
        self.calls, self.result, self.rc = [], result, rc

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if argv[1:3] == ["run", "--rm"]:
            return subprocess.CompletedProcess(argv, self.rc, self.result, "")
        if argv[1] == "inspect":
            return subprocess.CompletedProcess(argv, 0, "10.89.0.7\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def verb(self, *prefix):
        return [a for a, _ in self.calls if tuple(a[1 : 1 + len(prefix)]) == prefix]


def make(role, tmp_path, fake=None, env=None):
    env = {**KEY, "FACTORY_SANDBOX_LOG_DIR": str(tmp_path / "logs"), **(env or {})}
    return SandboxRunner(role, execute=fake or FakeEngine(), sleep=lambda s: None, env=env, which=lambda n: f"/usr/bin/{n}")


def go(r, ws):
    return r.run("PROMPT", allowed_tools=("Read",), timeout_s=30, max_cost_usd=1.0, cwd=str(ws))


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "work" / "repo"
    d.mkdir(parents=True)
    return d


def claude_run(fake):
    (argv,) = fake.verb("run", "--rm")
    return argv


def mounts(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]


@pytest.mark.parametrize("role,mode", [("triage", "ro"), ("plan", "ro"), ("review", "ro"), ("implement", "rw"), ("rework", "rw")])
def test_exactly_one_mount_writable_only_for_the_roles_that_write(tmp_path, ws, role, mode):
    fake = FakeEngine()
    assert go(make(role, tmp_path, fake), ws) == "the answer"
    assert mounts(claude_run(fake)) == [f"{ws.resolve()}:/workspace:{mode}"]


def test_chat_also_gets_its_skills_read_only_and_nothing_else(tmp_path, ws):
    fake = FakeEngine()
    go(make("chat", tmp_path, fake), ws)
    work, *skills = mounts(claude_run(fake))
    assert work == f"{ws.resolve()}:/workspace:rw"
    assert [m.rsplit(":", 2)[1:] for m in skills] == [[f"/home/sandbox/.claude/skills/{n}", "ro"] for n in runner.CHAT_SKILLS]
    assert all((runner.SKILLS_DIR / n / "SKILL.md").exists() for n in runner.CHAT_SKILLS)


def test_nothing_from_the_host_is_mounted_or_inherited_and_the_key_is_passed_by_name(tmp_path, ws):
    fake = FakeEngine()
    go(make("implement", tmp_path, fake, env={"GITHUB_TOKEN": "ghp_hosttoken"}), ws)
    argv = claude_run(fake)
    everything = " ".join(" ".join(a) for a, _ in fake.calls)
    assert "ghp_hosttoken" not in everything and "sk-secret-value" not in everything
    assert "CLAUDE_CODE_OAUTH_TOKEN" in argv and "--read-only" in argv and "--cap-drop=ALL" in argv
    assert (
        fake.calls[-1][1]["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-secret-value"
    )  # the engine reads it from its own environment


def test_every_role_runs_on_an_internal_network_through_the_proxy_with_no_bypass(tmp_path, ws):
    fake = FakeEngine()
    go(make("plan", tmp_path, fake), ws)
    (net_create,) = fake.verb("network", "create")
    assert "--internal" in net_create
    argv = claude_run(fake)
    assert "NO_PROXY=" in argv and any(a.startswith("HTTPS_PROXY=http://10.89.0.7:3128") for a in argv)
    assert all(a != "bridge" for a in argv)  # the sandbox itself is never on the network with a route out


def test_proxy_allows_only_the_anthropic_api(tmp_path):
    e = containers.Engine("docker", uid=1, gid=1, rootless=False, execute=FakeEngine())
    argv = runner.proxy_argv(e, "px", "net", tmp_path, "plan")
    assert argv.count("--allow") == 1 and "api.anthropic.com:443" in argv


def test_fails_closed_without_a_credential_a_workspace_or_an_engine(tmp_path, ws):
    fake = FakeEngine()
    with pytest.raises(SandboxError, match="no Claude sign-in"):
        go(make("plan", tmp_path, fake, env={"CLAUDE_CODE_OAUTH_TOKEN": ""}), ws)
    with pytest.raises(SandboxError, match="home directory"):
        go(make("plan", tmp_path, fake), tmp_path.home())
    r = SandboxRunner("plan", execute=fake, env=KEY, which=lambda n: None)
    with pytest.raises(SandboxError, match="not installed"):
        go(r, ws)
    with pytest.raises(SandboxError, match="unknown sandbox role"):
        SandboxRunner("deploy")
    assert fake.verb("run", "--rm") == []


def test_a_failed_or_malformed_session_is_an_error_and_cleanup_still_runs(tmp_path, ws):
    for fake in (FakeEngine(rc=1), FakeEngine(result="not json")):
        with pytest.raises(SandboxError):
            go(make("plan", tmp_path, fake), ws)
        assert len(fake.verb("rm", "-f")) == 2 and len(fake.verb("network", "rm")) == 1


def test_podman_is_refused_with_a_pointer_to_orbstack():
    with pytest.raises(containers.ContainerError, match="podman is no longer supported.*OrbStack"):
        containers.Engine("podman")
    assert containers.ENGINES == ("docker",)


def test_the_proxy_is_started_by_create_connect_start():
    calls = []
    e = containers.Engine(
        "docker",
        uid=1,
        gid=1,
        rootless=False,
        execute=lambda a, **k: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""),
    )
    e.start_detached(runner.proxy_argv(e, "px", "net", runner.Path("/l"), "plan"))
    assert [c[1] for c in calls] == ["create", "network", "start"]


def test_the_sandbox_never_names_the_retired_package():
    import pathlib

    for p in pathlib.Path(runner.__file__).parent.rglob("*.py"):
        assert "selfheal" not in p.read_text(), p


# ---- the egress proxy ----------------------------------------------------------------------------------------------


def test_parse_target():
    assert egress_proxy.parse_target("CONNECT", "API.Anthropic.com:443") == ("api.anthropic.com", 443)
    assert egress_proxy.parse_target("GET", "http://host.containers.internal:8100/x?y=1") == ("host.containers.internal", 8100)
    assert egress_proxy.parse_target("GET", "http://example.com/") == ("example.com", 80)
    assert egress_proxy.parse_target("GET", "/relative") is None and egress_proxy.parse_target("CONNECT", "nohost") is None


async def _exchange(proxy, request: bytes) -> bytes:
    server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(request)
        data = await asyncio.wait_for(r.read(4096), timeout=5)
        w.close()
        return data


def test_proxy_refuses_and_logs_anything_off_the_allowlist():
    lines = []
    proxy = egress_proxy.Proxy({"api.anthropic.com:443"}, "implement", lines.append)
    out = asyncio.run(_exchange(proxy, b"CONNECT evil.example:443 HTTP/1.1\r\nHost: evil.example\r\n\r\n"))
    assert out.startswith(b"HTTP/1.1 403")
    out = asyncio.run(_exchange(proxy, b"GET http://host.containers.internal:8100/api HTTP/1.1\r\nHost: h\r\n\r\n"))
    assert out.startswith(b"HTTP/1.1 403")  # implement may not reach the pipeline
    assert (
        len(lines) == 2
        and "BLOCKED step=implement CONNECT evil.example:443" in lines[0]
        and "host.containers.internal:8100" in lines[1]
    )
    assert lines[0].endswith("evil.example:443") and lines[0][:4].isdigit()


def test_proxy_tunnels_connect_and_forwards_plain_http_for_allowed_targets():
    async def scenario():
        async def upstream(r, w):
            head = await r.readuntil(b"\r\n\r\n")
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n" + (b"ok" if head.startswith(b"GET /api ") else b"??"))
            await w.drain()
            w.close()

        up = await asyncio.start_server(upstream, "127.0.0.1", 0)
        uport = up.sockets[0].getsockname()[1]
        async with up:
            proxy = egress_proxy.Proxy({f"127.0.0.1:{uport}"}, "plan", lambda _line: None)
            plain = await _exchange(
                proxy, f"GET http://127.0.0.1:{uport}/api HTTP/1.1\r\nHost: x\r\nProxy-Authorization: x\r\n\r\n".encode()
            )
            tunnel = await _exchange(proxy, f"CONNECT 127.0.0.1:{uport} HTTP/1.1\r\n\r\n".encode())
        return plain, tunnel

    plain, tunnel = asyncio.run(scenario())
    assert plain.endswith(b"ok") and tunnel.startswith(b"HTTP/1.1 200 Connection Established")


def test_proxy_refuses_to_start_without_an_allowlist():
    assert egress_proxy.main(["--listen", "127.0.0.1:0"]) == 2


def test_codex_signs_in_only_with_a_login_never_an_api_key_and_never_writes(tmp_path, ws):
    with pytest.raises(SandboxError, match="no Codex sign-in"):
        go(make_codex(tmp_path, {"OPENAI_API_KEY": "sk-ignored", "CODEX_API_KEY": "sk-ignored"}), ws)  # keys are not a way in
    with pytest.raises(SandboxError, match="only allowed for read-only"):
        SandboxRunner("implement", agent="codex")
    home = tmp_path / "ch"
    home.mkdir()
    (home / "auth.json").write_text("{}")
    fake = FakeEngine(result="the review text\n")
    r = make_codex(tmp_path, {"CODEX_HOME": str(home)}, fake)
    r.model = "gpt-5"
    assert go(r, ws) == "the review text"
    argv = claude_run(fake)
    assert "codex" in argv and "exec" in argv and argv[argv.index("-m") + 1] == "gpt-5" and "OPENAI_API_KEY" not in argv
    assert argv[-2] == "--"  # a prompt starting with `---` front matter is not read as an option
    with pytest.raises(SandboxError, match="no answer"):
        go(make_codex(tmp_path, {"CODEX_HOME": str(home)}, FakeEngine(result="  ")), ws)


def make_codex(tmp_path, env, fake=None):
    return SandboxRunner("review", agent="codex", execute=fake or FakeEngine(), sleep=lambda s: None, which=lambda n: f"/usr/bin/{n}",
                         env={"CODEX_HOME": str(tmp_path / "nocodex"), **env, "FACTORY_SANDBOX_LOG_DIR": str(tmp_path / "logs")})  # fmt: skip


def test_the_claude_reviewer_can_name_a_model(tmp_path, ws):
    fake = FakeEngine()
    r = SandboxRunner("review", model="claude-opus-5-5", execute=fake, sleep=lambda s: None, which=lambda n: f"/usr/bin/{n}",
                      env={**KEY, "FACTORY_SANDBOX_LOG_DIR": str(tmp_path / "logs")})  # fmt: skip
    go(r, ws)
    assert "--model" in claude_run(fake) and "claude-opus-5-5" in claude_run(fake)


def test_a_codex_subscription_login_works_with_a_throwaway_copy_and_its_own_hosts(tmp_path, ws):
    home = tmp_path / "codexhome"
    home.mkdir()
    (home / "auth.json").write_text('{"tokens": "login-secret"}')
    fake = FakeEngine(result="reviewed")
    copies = []
    real = fake.__call__

    def spy(argv, **kw):
        if argv[1:3] == ["run", "--rm"]:
            m = [a for a in argv if a.endswith(":/codex-home:rw")]
            copies.append(Path(m[0].rsplit(":/codex-home", 1)[0]))  # not split(":"): C:\\ on Windows
            assert (copies[0] / "auth.json").read_text() == '{"tokens": "login-secret"}'  # a copy exists while the review runs
        return real(argv, **kw)

    r = make_codex(tmp_path, {"CODEX_HOME": str(home)}, spy)
    assert go(r, ws) == "reviewed"
    assert not copies[0].exists() and (home / "auth.json").exists()  # the copy is gone, the real login untouched
    run_argv = next(a for a, _ in fake.calls if a[1:3] == ["run", "--rm"])
    assert "CODEX_HOME=/codex-home" in run_argv and "login-secret" not in " ".join(" ".join(a) for a, _ in fake.calls)
    assert len(mounts(run_argv)) == 2 and mounts(run_argv)[0].endswith(":/workspace:ro")
    hosts = " ".join(" ".join(a) for a, _ in fake.calls if "--allow" in a)
    assert "chatgpt.com:443" in hosts and "api.anthropic.com" not in hosts
    assert runner.reviewer_auth("codex", {"CODEX_HOME": str(home)}) == "codex login"
    assert (
        runner.reviewer_auth("codex", {"OPENAI_API_KEY": "x", "CODEX_HOME": str(tmp_path / "none")}) == ""
    )  # a key is not a sign-in
    assert runner.reviewer_auth("claude", {"ANTHROPIC_API_KEY": "x"}) == ""  # nor is this one
    assert runner.reviewer_auth("claude", {"CLAUDE_CODE_OAUTH_TOKEN": "t"}) == "CLAUDE_CODE_OAUTH_TOKEN"


def test_a_prompt_that_starts_with_a_skill_header_is_not_read_as_an_option():
    argv = runner.claude_command("---\nname: chat\n---\nhi", ["Read"], 1.0)
    assert argv[-2:] == ["--", "---\nname: chat\n---\nhi"]  # without `--` the CLI said: error: unknown option '---...'


def test_a_failed_agent_says_why_in_one_line():
    bad = subprocess.CompletedProcess(
        [], 1, "", "noise\nERROR: Your access token could not be refreshed. Please log out and sign in again.\n"
    )
    with pytest.raises(SandboxError, match="status 1: ERROR: Your access token could not be refreshed"):
        runner.parse_codex_result(bad)
    with pytest.raises(SandboxError, match="status 1: ERROR"):
        runner.parse_result(bad)
    out = json.dumps({"is_error": True, "result": "Failed to authenticate. API Error: 401 OAuth access token is invalid."})
    with pytest.raises(SandboxError, match="status 1: Failed to authenticate. API Error: 401 OAuth access token is invalid"):
        runner.parse_result(subprocess.CompletedProcess([], 1, out, "</untrusted-x>'"))  # the reason is in stdout, not stderr
    assert str(pytest.raises(SandboxError, runner.parse_result, subprocess.CompletedProcess([], 2, "", "")).value).endswith(
        "status 2"
    )


def test_each_call_records_its_cost_for_the_audit_log(tmp_path, ws):
    r = make("triage", tmp_path, FakeEngine('{"result": "ok", "session_id": "s1", "total_cost_usd": 0.0421}'))
    assert go(r, ws) == "ok" and r.sessions == [{"session": "s1", "cost_usd": 0.0421, "context": 0}]


def test_a_repo_with_requirements_gets_its_own_sandbox_image(tmp_path):
    """Live run: the implementer could not import fastapi; the repo's dependencies are baked into its own image."""
    from kiln import config, engine
    from kiln.sandbox import runner

    repo = tmp_path / "demo-api"
    repo.mkdir()
    (repo / "requirements.txt").write_text("fastapi==0.1\n")
    (repo / "requirements-dev.txt").write_text("-r requirements.txt\npytest\n")
    built = []

    class Eng:
        def build(self, ctx, image, containerfile):
            built.append((image, sorted(p.name for p in __import__("pathlib").Path(ctx).iterdir()), containerfile.read_text()))
            return 0

    assert runner.build_repo(repo, ("requirements-dev.txt",), engine=Eng()) == 0
    image, files, cf = built[0]
    assert image == "kiln-sandbox-demo-api:latest" and files == ["Containerfile", "requirements-dev.txt", "requirements.txt"]
    assert cf.startswith(f"FROM {runner.IMAGE}") and "-r /tmp/req/requirements-dev.txt" in cf
    (tmp_path / "f.toml").write_text(
        f'agent_runtime = "sandbox"\n[repos.api]\npath = "{repo.as_posix()}"\nsandbox_requirements = ["requirements-dev.txt"]\n'
    )
    c = config.load(tmp_path / "f.toml").for_repo("api")
    assert engine.sandboxed_runner("implement", c).image == "kiln-sandbox-demo-api:latest"
    assert engine.sandboxed_runner("implement").image == runner.IMAGE
    with pytest.raises(runner.SandboxError):
        runner.build_repo(repo, ("../secrets.txt",), engine=Eng())


def test_windows_is_told_to_use_docker_desktop():
    from kiln.sandbox import containers

    assert "Docker Desktop" in containers.install_hint("docker", "windows")
    assert "Docker Desktop" in containers.start_hint("docker", "windows")


def test_the_context_size_is_the_last_calls_not_the_runs_total(tmp_path, ws):
    usage = {
        "input_tokens": 9,
        "cache_read_input_tokens": 900,
        "iterations": [{"input_tokens": 1, "cache_read_input_tokens": 40}],
    }
    r = make("triage", tmp_path, FakeEngine(json.dumps({"result": "ok", "session_id": "s1", "usage": usage})))
    assert go(r, ws) == "ok" and r.sessions[0]["context"] == 41
