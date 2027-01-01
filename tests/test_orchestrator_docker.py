"""Tests for archie_orchestrator.docker — session discovery via docker subprocess."""

import json
import subprocess
from unittest.mock import MagicMock, patch

import pytest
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


# ---------------------------------------------------------------------------
# memory_view (the task scheduler's start check)
# ---------------------------------------------------------------------------


def _memory_run(info="8589934592\n", stats="", *, fail=None):
    """A ``subprocess.run`` stand-in answering ``docker info`` and ``docker stats``."""

    def run(cmd, **kwargs):
        if fail == cmd[1]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="daemon down")
        stdout = info if cmd[1] == "info" else stats
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    return run


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0B", 0),
        ("312kB", 312_000),
        ("1.5GiB", 1536 * 1024**2),
        (" 200MiB ", 200 * 1024**2),
        ("2GB", 2 * 1000**3),
    ],
)
def test_parse_size(text, expected):
    assert parse_size(text) == expected


@pytest.mark.parametrize("text", ["", "12", "1.5 parsecs", "GiB"])
def test_parse_size_rejects_other_text(text):
    with pytest.raises(ValueError, match="not a size"):
        parse_size(text)


def test_memory_view_sums_containers_and_finds_the_largest_session():
    stats = (
        "archie-proj-01abc12345\t1GiB / 8GiB\n"
        "archie-other-01abc12346\t512MiB / 8GiB\n"
        "postgres\t2GiB / 8GiB\n"
        "archie-new-01abc12347\t-- / --\n"
    )
    with patch("archie_orchestrator.docker.subprocess.run", side_effect=_memory_run(stats=stats)):
        view = memory_view()
    assert view == MemoryView(
        total=8 * 1024**3, used=3 * 1024**3 + 512 * 1024**2, largest_session=1024**3
    )
    assert view.free == 8 * 1024**3 - view.used


def test_memory_view_with_nothing_running_has_no_largest_session():
    with patch("archie_orchestrator.docker.subprocess.run", side_effect=_memory_run()):
        view = memory_view()
    assert (view.used, view.largest_session, view.free) == (0, 0, 8589934592)


def test_memory_view_free_is_never_negative():
    assert MemoryView(total=1, used=5, largest_session=5).free == 0


@pytest.mark.parametrize(
    ("run", "message"),
    [
        (_memory_run(fail="info"), "daemon down"),
        (_memory_run(fail="stats"), "daemon down"),
        (_memory_run(info="lots\n"), "MemTotal isn't a number"),
        (_memory_run(stats="archie-proj-01abc12345\tplenty / 8GiB\n"), "unreadable usage"),
    ],
)
def test_memory_view_errors_are_docker_errors(run, message):
    with patch("archie_orchestrator.docker.subprocess.run", side_effect=run):
        with pytest.raises(DockerError, match=message):
            memory_view()


def test_memory_view_timeout_is_a_docker_error():
    with patch(
        "archie_orchestrator.docker.subprocess.run",
        side_effect=subprocess.TimeoutExpired(["docker", "info"], 20),
    ):
        with pytest.raises(DockerError, match="timed out"):
            memory_view()
