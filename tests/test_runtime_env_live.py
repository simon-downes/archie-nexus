"""Shell and exec subprocesses get credential/settings variables from the held host config."""

import os

import pytest
from archie_agent import host_config
from archie_agent.exec.tool import run_exec
from archie_agent.exec.tools import _runtime_env
from archie_agent.exec.tools._subprocess import run_shell
from archie_shared.config import home_dir

from tests.credential_fakes import TEST_ADMIN_ID, credential_store, seed_credential

SCALR = "plugins:\n  scalr:\n    settings: {hostname: %s, account: acct}\n"


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setattr(_runtime_env, "_cache", None)
    monkeypatch.setattr(_runtime_env, "_last_good", None)
    monkeypatch.delenv("SCALR_TOKEN", raising=False)
    monkeypatch.delenv("SCALR_HOSTNAME", raising=False)


def _write_config(text: str) -> None:
    path = home_dir() / "config.yaml"
    path.write_text(text)
    st = path.stat()  # bump mtime so back-to-back writes are never seen as unchanged
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


async def test_shell_sees_login_and_settings_changes_without_restart():
    _write_config(SCALR % "one.example")
    seed_credential("scalr", {"token": "first"})
    result = await run_shell('printf "%s %s" "$SCALR_TOKEN" "$SCALR_HOSTNAME"')
    assert result.stdout == "first one.example"

    _write_config(SCALR % "two.example")
    seed_credential("scalr", {"token": "second"})
    host_config.current().sync()  # what the periodic sync does (plan 090)
    result = await run_shell('printf "%s %s" "$SCALR_TOKEN" "$SCALR_HOSTNAME"')
    assert result.stdout == "second two.example"


async def test_runtime_env_is_cached_until_a_sync_changes_something(monkeypatch):
    _write_config(SCALR % "one.example")
    calls = []
    real = _runtime_env._compute

    def counting():
        calls.append(1)
        return real()

    monkeypatch.setattr(_runtime_env, "_compute", counting)
    for _ in range(3):
        _runtime_env.runtime_env()
    # The first compute fetched credentials, which moved the generation; one more compute
    # from the held values, then the cache holds.
    assert len(calls) == 2
    _write_config(SCALR % "two.example")
    _runtime_env.runtime_env()
    assert len(calls) == 2  # an edit on the host isn't seen until a sync
    host_config.current().sync()
    assert _runtime_env.runtime_env()[0]["SCALR_HOSTNAME"] == "two.example"
    assert len(calls) == 3


async def test_broken_config_runs_command_with_warning():
    _write_config("plugins:\n  nosuchplugin: {}\n")
    result = await run_shell("echo ran")
    assert result.returncode == 0
    assert result.stdout.strip() == "ran"
    assert result.stderr.startswith("[archie warning: credentials and plugin settings")
    assert "nosuchplugin" in result.stderr


async def test_broken_config_keeps_last_good_values():
    _write_config(SCALR % "one.example")
    seed_credential("scalr", {"token": "kept"})
    await run_shell("true")
    _write_config("plugins: [unclosed\n")
    host_config.current().sync()
    result = await run_shell('printf "%s" "$SCALR_TOKEN"')
    assert result.stdout == "kept"
    assert result.stderr == ""


def test_a_failed_compute_keeps_the_last_good_variables(monkeypatch):
    """kr111: a compute that fails after a good one serves the good variables, no warning."""
    results = iter([({"SCALR_TOKEN": "good"}, None), ({}, "credentials were not loaded: x")])
    keys = iter([(1, 1), (1, 2)])
    monkeypatch.setattr(_runtime_env, "_compute", lambda: next(results))
    monkeypatch.setattr(_runtime_env, "_key", lambda: next(keys))
    assert _runtime_env.runtime_env() == ({"SCALR_TOKEN": "good"}, None)
    assert _runtime_env.runtime_env() == ({"SCALR_TOKEN": "good"}, None)


def test_an_unexpected_error_is_named_by_type_only(monkeypatch):
    """kr110: an error that may quote a credential shows only its type in the warning."""
    from archie_shared.credentials import runtime

    def boom(*args, **kwargs):
        raise ValueError("tok-SECRET")

    monkeypatch.setattr(runtime, "runtime_environment", boom)
    assert _runtime_env._compute() == (
        {},
        "credentials and plugin settings were not loaded: ValueError",
    )


async def test_store_error_warning_does_not_quote_the_store():
    from archie_orchestrator.credential_store import CredentialStore
    from archie_orchestrator.crypto import SecretBox

    _write_config(SCALR % "one.example")
    other = SecretBox(bytes(range(1, 33)))  # a row the orchestrator's key can't decrypt
    CredentialStore(credential_store().db, box_source=lambda: other).put(
        "scalr", TEST_ADMIN_ID, {"token": "s3cret"}
    )
    result = await run_shell("true")
    assert "[archie warning:" in result.stderr
    assert "s3cret" not in result.stderr


async def test_exec_runner_sees_current_credentials(tmp_path):
    _write_config(SCALR % "one.example")
    seed_credential("scalr", {"token": "exec-token"})
    source = "import os\nasync def main():\n    return os.environ.get('SCALR_TOKEN')\n"
    envelope = await run_exec(source, run_root=tmp_path, python=_python())
    assert envelope.ok, envelope.error
    assert envelope.return_value == "exec-token"


def _python() -> str:
    import sys

    return sys.executable


async def test_shells_inside_exec_inherit_the_runners_environment(tmp_path):
    """The runner has no host config of its own; its shells reuse what the agent passed."""
    _write_config(SCALR % "one.example")
    seed_credential("scalr", {"token": "inherited"})
    source = (
        "async def main():\n    out = await shell('printf %s \"$SCALR_TOKEN\"')\n    return out\n"
    )
    envelope = await run_exec(source, run_root=tmp_path, python=_python())
    assert envelope.ok, envelope.error
    assert "inherited" in envelope.return_value
    assert "archie warning" not in envelope.return_value


class _FlakyOrchestrator:
    """Answers from the temp home, except while ``down``."""

    def __init__(self):
        self.down = False

    def sync(self, request):
        from archie_orchestrator.agent_api import answer_sync
        from archie_shared.schemas import load_nexus_config

        if self.down and request.credentials:
            raise host_config.HostConfigError("orchestrator down")
        store = credential_store()
        return answer_sync(
            request,
            load_config=load_nexus_config,
            lookup=lambda provider: store.get(provider, TEST_ADMIN_ID),
        )


def _flaky_host(monkeypatch) -> _FlakyOrchestrator:
    source = _FlakyOrchestrator()
    monkeypatch.setattr(host_config, "source_from_env", lambda: source)
    host_config.current()
    return source


def test_a_failed_first_compute_is_retried(monkeypatch):
    """An unreachable orchestrator at the first command doesn't stick for the session."""
    now = [1000.0]
    monkeypatch.setattr(_runtime_env, "_clock", lambda: now[0])
    _write_config(SCALR % "one.example")
    seed_credential("scalr", {"token": "after-recovery"})
    source = _flaky_host(monkeypatch)
    source.down = True
    env, warning = _runtime_env.runtime_env()
    assert "SCALR_TOKEN" not in env and "orchestrator down" in warning
    source.down = False
    now[0] += _runtime_env.RETRY_AFTER - 1
    assert "orchestrator down" in _runtime_env.runtime_env()[1]  # not retried yet
    now[0] += 1
    env, warning = _runtime_env.runtime_env()
    assert (env.get("SCALR_TOKEN"), warning) == ("after-recovery", None)
