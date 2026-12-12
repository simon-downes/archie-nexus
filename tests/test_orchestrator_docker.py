"""Tests for archie_orchestrator.docker — session discovery via docker subprocess."""

import json
import subprocess
from unittest.mock import MagicMock, patch

import pytest
from archie_orchestrator import docker
from archie_orchestrator.docker import (
    DockerError,
    MemoryView,
    RunningContainer,
    container_running,
    list_sessions,
    memory_view,
    parse_size,
    run_container,
    wait_for_ready,
)

GB = 1024**3


def _make_run_result(stdout: str = "", returncode: int = 0) -> MagicMock:
    """Helper to build a mock subprocess.CompletedProcess."""
    mock = MagicMock()
    mock.returncode = returncode
    mock.stdout = stdout
    mock.stderr = ""
    return mock


def _ps_line(name: str, status: str = "Up 2 hours") -> str:
    """Build a JSON line as docker ps --format '{{json .}}' would emit."""
    return json.dumps({"Names": name, "Status": status})


def _port_result(port: str | None) -> MagicMock:
    """Mock result for docker port query."""
    if port is None:
        return _make_run_result(stdout="", returncode=1)
    return _make_run_result(stdout=f"127.0.0.1:{port}\n", returncode=0)


# --- Tests ---


def test_list_sessions_two_archie_containers():
    """Two archie containers in docker ps → two RunningContainers."""
    ps_output = "\n".join(
        [
            _ps_line("archie-myproject-01abc12345", "Up 3 hours"),
            _ps_line("archie-otherapp-01def67890", "Up 1 hour"),
        ]
    )

    port_results = {
        "archie-myproject-01abc12345": _port_result("32771"),
        "archie-otherapp-01def67890": _port_result("32772"),
    }

    def mock_run(cmd, **kwargs):
        if cmd[0:2] == ["docker", "ps"]:
            return _make_run_result(stdout=ps_output)
        # docker port <name> <port>
        name = cmd[2]
        return port_results[name]

    with patch("archie_orchestrator.docker.subprocess.run", side_effect=mock_run):
        sessions = list_sessions()

    assert len(sessions) == 2
    by_id = {s.session_id: s for s in sessions}

    assert "myproject-01abc12345" in by_id
    assert by_id["myproject-01abc12345"].port == 32771
    assert by_id["myproject-01abc12345"].container_name == "archie-myproject-01abc12345"
    assert by_id["myproject-01abc12345"].docker_status == "Up 3 hours"
    assert all(isinstance(s, RunningContainer) for s in sessions)

    assert "otherapp-01def67890" in by_id
    assert by_id["otherapp-01def67890"].port == 32772


def test_list_sessions_empty_docker_ps():
    """Empty docker ps output → returns empty list."""
    with patch(
        "archie_orchestrator.docker.subprocess.run",
        return_value=_make_run_result(stdout=""),
    ):
        sessions = list_sessions()
    assert sessions == []


def test_list_sessions_non_archie_containers_filtered():
    """Containers not matching archie name pattern are excluded."""
    ps_output = "\n".join(
        [
            _ps_line("archie-myproject-01abc12345", "Up 1 hour"),
            _ps_line("postgres-db", "Up 2 days"),
            _ps_line("nginx-proxy", "Up 1 week"),
        ]
    )

    def mock_run(cmd, **kwargs):
        if cmd[0:2] == ["docker", "ps"]:
            return _make_run_result(stdout=ps_output)
        # docker port — only called for the archie container
        return _port_result("32771")

    with patch("archie_orchestrator.docker.subprocess.run", side_effect=mock_run):
        sessions = list_sessions()

    assert len(sessions) == 1
    assert sessions[0].session_id == "myproject-01abc12345"


def test_list_sessions_port_none_when_not_published():
    """Container with no published port → port is None."""
    ps_output = _ps_line("archie-myproject-01abc12345", "Up 30 seconds")

    def mock_run(cmd, **kwargs):
        if cmd[0:2] == ["docker", "ps"]:
            return _make_run_result(stdout=ps_output)
        return _port_result(None)

    with patch("archie_orchestrator.docker.subprocess.run", side_effect=mock_run):
        sessions = list_sessions()

    assert len(sessions) == 1
    assert sessions[0].port is None


def test_list_sessions_docker_ps_failure():
    """docker ps returning non-zero → DockerError, not "nothing runs" (082)."""
    result = _make_run_result(stdout="", returncode=1)
    result.stderr = "Cannot connect to the Docker daemon"
    with patch("archie_orchestrator.docker.subprocess.run", return_value=result):
        with pytest.raises(DockerError, match="Cannot connect to the Docker daemon"):
            list_sessions()


def test_list_sessions_docker_missing_raises_oserror():
    with patch(
        "archie_orchestrator.docker.subprocess.run", side_effect=FileNotFoundError("docker")
    ):
        with pytest.raises(OSError):
            list_sessions()


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "expected"),
    [
        (0, "true\n", "", True),
        (0, "false\n", "", False),
        (1, "", "Error: No such object: archie-p-01abc12345\n", False),
        (1, "", "Error response from daemon: no such container: archie-p-01abc12345", False),
    ],
    ids=["running", "not-running", "no-such-object", "no-such-container"],
)
def test_container_running(returncode, stdout, stderr, expected):
    result = _make_run_result(stdout=stdout, returncode=returncode)
    result.stderr = stderr
    with patch("archie_orchestrator.docker.subprocess.run", return_value=result) as run:
        assert container_running("archie-p-01abc12345") is expected
    assert run.call_args.args[0] == [
        "docker",
        "inspect",
        "-f",
        "{{.State.Running}}",
        "archie-p-01abc12345",
    ]
    assert run.call_args.kwargs["timeout"] == 10


def test_container_running_docker_failure_raises():
    """A daemon failure is not "container gone": the caller can't tell either way."""
    result = _make_run_result(returncode=1)
    result.stderr = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock"
    with patch("archie_orchestrator.docker.subprocess.run", return_value=result):
        with pytest.raises(DockerError, match="Cannot connect to the Docker daemon"):
            container_running("archie-p-01abc12345")


def test_container_running_timeout_raises():
    with patch(
        "archie_orchestrator.docker.subprocess.run",
        side_effect=subprocess.TimeoutExpired(["docker", "inspect"], 10),
    ):
        with pytest.raises(DockerError, match="timed out"):
            container_running("archie-p-01abc12345")


def test_wait_for_ready_reports_a_removed_container_as_exited():
    gone = _make_run_result(returncode=1)
    gone.stderr = "Error: No such object: archie-p-01abc12345"
    with patch("archie_orchestrator.docker.subprocess.run", return_value=gone):
        with pytest.raises(DockerError, match="exited during startup"):
            wait_for_ready("archie-p-01abc12345", ["docker", "run", "--rm"], timeout=5)


def test_wait_for_ready_inspect_failure_aborts_with_the_docker_error():
    down = _make_run_result(returncode=1)
    down.stderr = "Cannot connect to the Docker daemon"
    with patch("archie_orchestrator.docker.subprocess.run", return_value=down) as run:
        with pytest.raises(DockerError, match="Cannot connect to the Docker daemon"):
            wait_for_ready("archie-p-01abc12345", ["docker", "run", "--rm"], timeout=5)
    run.assert_called_once()  # startup is abandoned at once, as before


def test_list_sessions_malformed_json_line():
    """docker ps output containing a malformed JSON line → that line is skipped."""
    ps_output = "\n".join(
        [
            _ps_line("archie-myproject-01abc12345", "Up 1 hour"),
            "this is not json",
            _ps_line("archie-otherapp-01def67890", "Up 2 hours"),
        ]
    )

    def mock_run(cmd, **kwargs):
        if cmd[0:2] == ["docker", "ps"]:
            return _make_run_result(stdout=ps_output)
        return _port_result("32771")

    with patch("archie_orchestrator.docker.subprocess.run", side_effect=mock_run):
        sessions = list_sessions()

    # Malformed line skipped; valid archie containers still returned
    assert len(sessions) == 2
    session_ids = {s.session_id for s in sessions}
    assert "myproject-01abc12345" in session_ids
    assert "otherapp-01def67890" in session_ids


def test_run_container_adds_env_to_the_cli_environment(monkeypatch):
    """The token reaches ``docker`` through its environment; PATH and the rest are kept."""
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/docker.sock")
    with patch("archie_orchestrator.docker.subprocess.run", return_value=_make_run_result()) as run:
        run_container(
            ["docker", "run", "-e", "ARCHIE_AGENT_TOKEN"], env={"ARCHIE_AGENT_TOKEN": "t"}
        )
    env = run.call_args.kwargs["env"]
    assert env["ARCHIE_AGENT_TOKEN"] == "t"
    assert env["DOCKER_HOST"] == "unix:///tmp/docker.sock"
    assert "PATH" in env


def test_run_container_without_env_inherits_the_environment():
    with patch("archie_orchestrator.docker.subprocess.run", return_value=_make_run_result()) as run:
        run_container(["docker", "run"])
    assert run.call_args.kwargs["env"] is None


def test_run_failure_error_never_includes_the_token():
    failed = _make_run_result(returncode=125)
    failed.stderr = "docker: invalid reference format"
    with (
        patch("archie_orchestrator.docker.subprocess.run", return_value=failed),
        pytest.raises(DockerError) as exc,
    ):
        run_container(
            ["docker", "run", "-e", "ARCHIE_AGENT_TOKEN"], env={"ARCHIE_AGENT_TOKEN": "s3cret"}
        )
    assert "s3cret" not in str(exc.value)


# --- memory_view (plan 131 M4, from PR #112) ---


def _fake_docker(monkeypatch, info: str, stats: str) -> list[list[str]]:
    """Answer ``docker info`` and ``docker stats`` without Docker; return the commands."""
    seen: list[list[str]] = []

    def run(cmd, **kwargs):
        seen.append(cmd)
        return _make_run_result(stdout=info if cmd[1] == "info" else stats)

    monkeypatch.setattr(docker.subprocess, "run", run)
    return seen


def test_memory_view_sums_usage_and_finds_the_largest_session(monkeypatch):
    stats = (
        "archie-proj-01abc12345\t1GiB / 16GiB\n"
        "archie-other-01def67890\t512MiB / 16GiB\n"
        "postgres\t3GiB / 16GiB\n"
        "archie-new-01fed00001\t-- / --\n"
    )
    seen = _fake_docker(monkeypatch, f"{16 * GB}\n", stats)
    view = memory_view()
    assert view == MemoryView(total=16 * GB, used=4 * GB + 512 * 1024**2, largest_session=1 * GB)
    assert view.free == 16 * GB - view.used
    assert [cmd[:2] for cmd in seen] == [["docker", "info"], ["docker", "stats"]]


def test_memory_view_with_no_session_has_no_largest(monkeypatch):
    _fake_docker(monkeypatch, f"{8 * GB}", "postgres\t9GiB / 8GiB\n")
    view = memory_view()
    assert (view.largest_session, view.free) == (0, 0)


@pytest.mark.parametrize(
    ("info", "stats"),
    [("lots", ""), (str(GB), "archie-proj-01abc12345\tlots / 16GiB\n")],
)
def test_memory_view_unreadable_output_is_a_docker_error(monkeypatch, info, stats):
    _fake_docker(monkeypatch, info, stats)
    with pytest.raises(DockerError):
        memory_view()


def test_memory_view_docker_failure_and_timeout_are_docker_errors(monkeypatch):
    monkeypatch.setattr(
        docker.subprocess, "run", lambda cmd, **kwargs: _make_run_result(returncode=1)
    )
    with pytest.raises(DockerError):
        memory_view()

    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(docker.subprocess, "run", hang)
    with pytest.raises(DockerError, match="timed out"):
        memory_view()


def test_parse_size():
    assert parse_size("1.5GiB") == int(1.5 * GB)
    assert parse_size("312kB") == 312_000
    assert parse_size("0B") == 0
    for bad in ("--", "12", "3 parsecs"):
        with pytest.raises(ValueError):
            parse_size(bad)
