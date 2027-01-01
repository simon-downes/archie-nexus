"""EKS kubeconfig: discovery, rendering, write rules and the startup hook (plan 136).

Fixtures ``home`` and ``use_settings`` come from ``conftest.py``. ``discover`` cases use an
injected runner; ``run_aws`` and ``start`` run a fake ``aws`` script on ``PATH``.
"""

import base64
import logging
import os
import shutil
import stat
import subprocess
import threading
from pathlib import Path

import pytest
import yaml
from archie_plugins.aws import kubeconfig, startup
from archie_plugins.aws import profiles as profiles_module
from archie_plugins.aws.kubeconfig import (
    HEADER,
    Cluster,
    KubeconfigError,
    discover,
    render,
    run_aws,
    write,
)

REGION = "eu-west-1"


def _arn(profile: str, name: str) -> str:
    return f"arn:aws:eks:{REGION}:acct-{profile}:cluster/{name}"


def _ca(name: str) -> str:
    return base64.b64encode(f"{name}-ca".encode()).decode()


def _described(profile: str, name: str, **overrides) -> dict:
    cluster = {
        "arn": _arn(profile, name),
        "endpoint": f"https://{name}.example.eks.amazonaws.com",
        "certificateAuthority": {"data": _ca(name)},
        "status": "ACTIVE",
    }
    cluster.update(overrides)
    return {"cluster": cluster}


class FakeRunner:
    """Answers ``aws`` argument lists from per-profile cluster maps; records every call."""

    def __init__(self, clusters: dict[str, list[str]], *, describe=None, errors=None):
        self.clusters = clusters
        self.describe = describe or {}
        self.errors = errors or {}  # (profile, op) -> list of exceptions raised in order
        self.calls: list[list[str]] = []
        self.lock = threading.Lock()

    def __call__(self, args):
        args = list(args)
        with self.lock:
            self.calls.append(args)
        op = args[1]
        profile = args[args.index("--profile") + 1]
        pending = self.errors.get((profile, op))
        if pending:
            raise pending.pop(0)
        if op == "list-clusters":
            return {"clusters": self.clusters[profile]}
        name = args[args.index("--name") + 1]
        return self.describe.get((profile, name), _described(profile, name))


def _cluster(profile: str, name: str) -> Cluster:
    return Cluster(
        profile,
        name,
        _arn(profile, name),
        f"https://{name}.example.eks.amazonaws.com",
        _ca(name),
        REGION,
    )


def _kube(home: Path) -> Path:
    return home / ".kube" / "config"


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _no_sleep(_seconds):
    raise AssertionError("unexpected retry")


# --- discover ---------------------------------------------------------------


def test_discover_lists_and_describes_each_profile():
    run = FakeRunner({"staging": ["b", "a"], "management": []})
    found = discover(["staging", "management"], REGION, run=run, sleep=_no_sleep)
    assert found == [_cluster("staging", "a"), _cluster("staging", "b")]
    assert sorted(run.calls) == sorted(
        [
            ["eks", "list-clusters", "--profile", "staging", "--region", REGION],
            ["eks", "list-clusters", "--profile", "management", "--region", REGION],
            ["eks", "describe-cluster", "--name", "b", "--profile", "staging", "--region", REGION],
            ["eks", "describe-cluster", "--name", "a", "--profile", "staging", "--region", REGION],
        ]
    )


def test_discover_sorts_by_context_across_profiles():
    run = FakeRunner({"prod": ["main"], "dev": ["main"]})
    found = discover(["prod", "dev"], REGION, run=run, sleep=_no_sleep)
    assert [c.context for c in found] == ["dev/main", "prod/main"]


def test_discover_with_no_profiles_makes_no_calls():
    run = FakeRunner({})
    assert discover([], REGION, run=run) == []
    assert run.calls == []


def test_failing_profile_skipped_and_others_kept(caplog):
    run = FakeRunner(
        {"dev": ["main"], "security": []},
        errors={("security", "list-clusters"): [KubeconfigError("AccessDenied")]},
    )
    with caplog.at_level(logging.WARNING, logger=kubeconfig.__name__):
        found = discover(["dev", "security"], REGION, run=run, sleep=_no_sleep)
    assert found == [_cluster("dev", "main")]
    assert "Cannot list EKS clusters for AWS profile security: AccessDenied" in caplog.text


@pytest.mark.parametrize(
    "overrides",
    [
        {"endpoint": None},
        {"endpoint": "http://plain.example"},
        {"certificateAuthority": {}},
        {"certificateAuthority": {"data": "not base64!"}},
        {"certificateAuthority": None},
        {"arn": ""},
    ],
)
def test_incomplete_cluster_skipped_with_warning(caplog, overrides):
    run = FakeRunner(
        {"dev": ["new", "main"]},
        describe={("dev", "new"): _described("dev", "new", status="CREATING", **overrides)},
    )
    with caplog.at_level(logging.WARNING, logger=kubeconfig.__name__):
        found = discover(["dev"], REGION, run=run, sleep=_no_sleep)
    assert found == [_cluster("dev", "main")]
    assert "dev/new" in caplog.text
    assert "CREATING" in caplog.text


def test_describe_failure_skips_only_that_cluster(caplog):
    run = FakeRunner(
        {"dev": ["broken", "main"]},
        errors={("dev", "describe-cluster"): [KubeconfigError("throttled", retryable=True)]},
    )
    with caplog.at_level(logging.WARNING, logger=kubeconfig.__name__):
        found = discover(["dev"], REGION, run=run, sleep=_no_sleep)
    assert found == [_cluster("dev", "main")]
    assert "Cannot describe EKS cluster dev/broken: throttled" in caplog.text


def test_retryable_list_failure_retried_once_after_delay():
    sleeps = []
    run = FakeRunner(
        {"dev": ["main"]},
        errors={("dev", "list-clusters"): [KubeconfigError("socket", retryable=True)]},
    )
    found = discover(["dev"], REGION, run=run, retry_delay=5.0, sleep=sleeps.append)
    assert found == [_cluster("dev", "main")]
    assert sleeps == [5.0]
    assert [c[1] for c in run.calls].count("list-clusters") == 2


def test_second_retryable_failure_skips_profile(caplog):
    sleeps = []
    run = FakeRunner(
        {"dev": ["main"]},
        errors={
            ("dev", "list-clusters"): [
                KubeconfigError("first", retryable=True),
                KubeconfigError("second", retryable=True),
            ]
        },
    )
    with caplog.at_level(logging.WARNING, logger=kubeconfig.__name__):
        assert discover(["dev"], REGION, run=run, sleep=sleeps.append) == []
    assert sleeps == [kubeconfig.RETRY_DELAY_S]
    assert "profile dev: second" in caplog.text


def test_non_retryable_list_failure_not_retried():
    run = FakeRunner(
        {"dev": ["main"]},
        errors={("dev", "list-clusters"): [KubeconfigError("the aws CLI is not installed")]},
    )
    assert discover(["dev"], REGION, run=run, sleep=_no_sleep) == []
    assert len(run.calls) == 1


@pytest.mark.parametrize("reply", [[], {"clusters": "x"}, {"clusters": [1]}, {}])
def test_unexpected_list_output_skips_profile(reply, caplog):
    def run(args):
        return reply

    with caplog.at_level(logging.WARNING, logger=kubeconfig.__name__):
        assert discover(["dev"], REGION, run=run, sleep=_no_sleep) == []
    assert "unexpected list-clusters output" in caplog.text


# --- render -----------------------------------------------------------------


def test_render_contexts_clusters_and_exec_users():
    text = render([_cluster("prod", "main"), _cluster("dev", "main")])
    assert text.splitlines()[0] == HEADER
    doc = yaml.safe_load(text)
    assert "current-context" not in doc
    assert doc["apiVersion"] == "v1"
    assert doc["kind"] == "Config"
    assert [c["name"] for c in doc["contexts"]] == ["dev/main", "prod/main"]
    assert doc["contexts"][0]["context"] == {
        "cluster": _arn("dev", "main"),
        "user": "dev/main",
    }
    clusters = {c["name"]: c["cluster"] for c in doc["clusters"]}
    assert clusters[_arn("dev", "main")] == {
        "server": "https://main.example.eks.amazonaws.com",
        "certificate-authority-data": _ca("main"),
    }
    users = {u["name"]: u["user"]["exec"] for u in doc["users"]}
    assert users["prod/main"] == {
        "apiVersion": "client.authentication.k8s.io/v1beta1",
        "command": "aws",
        "args": [
            "--region",
            REGION,
            "eks",
            "get-token",
            "--cluster-name",
            "main",
            "--output",
            "json",
        ],
        "env": [{"name": "AWS_PROFILE", "value": "prod"}],
        "interactiveMode": "Never",
    }


def test_render_lists_a_shared_cluster_once():
    shared = _cluster("prod", "main")
    other = Cluster("prod-admin", "main", shared.arn, shared.endpoint, shared.ca_data, REGION)
    doc = yaml.safe_load(render([shared, other]))
    assert [c["name"] for c in doc["clusters"]] == [shared.arn]
    assert [u["name"] for u in doc["users"]] == ["prod-admin/main", "prod/main"]


def test_render_quotes_hostile_values():
    hostile = Cluster(
        "dev",
        "main",
        "arn:x",
        "https://h.example\ncurrent-context: evil",
        "ca: {x}",
        REGION,
    )
    doc = yaml.safe_load(render([hostile]))
    assert "current-context" not in doc
    assert doc["clusters"][0]["cluster"]["server"] == "https://h.example\ncurrent-context: evil"


@pytest.mark.skipif(shutil.which("kubectl") is None, reason="kubectl not installed")
def test_kubectl_reads_rendered_config(tmp_path):
    path = tmp_path / "config"
    path.write_text(render([_cluster("prod", "main"), _cluster("dev", "main")]))
    listed = subprocess.run(
        ["kubectl", "config", "get-contexts", "-o", "name", "--kubeconfig", str(path)],
        capture_output=True,
        text=True,
    )
    assert listed.returncode == 0, listed.stderr
    assert listed.stdout.split() == ["dev/main", "prod/main"]
    current = subprocess.run(
        ["kubectl", "config", "current-context", "--kubeconfig", str(path)],
        capture_output=True,
        text=True,
    )
    assert current.returncode != 0


# --- write ------------------------------------------------------------------


def test_write_creates_private_file(home):
    assert write([_cluster("dev", "main")], home) == _kube(home)
    assert _kube(home).read_text() == render([_cluster("dev", "main")])
    assert _mode(_kube(home)) == 0o600
    assert _mode(_kube(home).parent) == 0o700


def test_write_replaces_generated_file(home):
    write([_cluster("dev", "old")], home)
    os.chmod(_kube(home), 0o644)
    write([_cluster("dev", "main")], home)
    assert _kube(home).read_text() == render([_cluster("dev", "main")])
    assert _mode(_kube(home)) == 0o600


def test_write_without_clusters_writes_nothing(home):
    assert write([], home) is None
    assert not (home / ".kube").exists()


@pytest.mark.parametrize("existing", ["apiVersion: v1\n", "", " " + HEADER + "\n"])
def test_hand_written_file_left_byte_identical(home, caplog, existing):
    target = _kube(home)
    target.parent.mkdir()
    target.write_text(existing)
    with caplog.at_level(logging.WARNING, logger=kubeconfig.__name__):
        assert write([_cluster("dev", "main")], home) is None
    assert target.read_text() == existing
    assert sorted(p.name for p in target.parent.iterdir()) == ["config"]
    assert "~/.kube/config was not generated by Archie; refusing to overwrite it" in caplog.text


@pytest.mark.parametrize(
    ("mounted", "message"),
    [
        (".kube", "~/.kube is mounted from the host; not writing the EKS kubeconfig"),
        ("config", "~/.kube/config is mounted from the host; not writing the EKS kubeconfig"),
    ],
)
def test_mounted_kube_dir_skipped(home, monkeypatch, caplog, mounted, message):
    target = _kube(home)
    target.parent.mkdir()
    target.write_text("mine\n")
    monkeypatch.setattr(profiles_module.os.path, "ismount", lambda p: Path(p).name == mounted)
    with caplog.at_level(logging.WARNING, logger=kubeconfig.__name__):
        assert write([_cluster("dev", "main")], home) is None
    assert target.read_text() == "mine\n"
    assert message in caplog.text


# --- run_aws with a fake aws CLI ----------------------------------------------

FAKE_AWS = """#!/bin/bash
printf '%s\\n' "$*" >> "$FAKE_AWS_LOG"
case "${FAKE_AWS_MODE:-ok}" in
  fail) echo "" >&2; echo "An error occurred (AccessDenied) when calling ListClusters" >&2
        echo "second line" >&2; exit 254 ;;
  silent) exit 3 ;;
  badjson) echo "not json"; exit 0 ;;
  slow) exec sleep 5 ;;
  gate) while [ ! -e "$FAKE_AWS_GATE" ]; do sleep 0.05; done ;;
esac
case "$2" in
  list-clusters) echo '{"clusters": ["main"]}' ;;
  describe-cluster) echo '{"cluster": {"arn": "arn:aws:eks:eu-west-1:1:cluster/'"$4"'",
    "endpoint": "https://'"$4"'.example", "certificateAuthority": {"data": "Q0E="}}}' ;;
esac
"""


@pytest.fixture
def fake_aws(tmp_path, monkeypatch):
    """Put a fake ``aws`` first on PATH; return its call log."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "aws"
    script.write_text(FAKE_AWS)
    script.chmod(0o755)
    log = tmp_path / "aws.log"
    log.touch()
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_AWS_LOG", str(log))
    return log


def test_run_aws_appends_json_output_and_parses(fake_aws):
    assert run_aws(["eks", "list-clusters", "--profile", "dev"]) == {"clusters": ["main"]}
    assert fake_aws.read_text() == "eks list-clusters --profile dev --output json\n"


def test_run_aws_nonzero_exit_is_retryable_with_first_stderr_line(fake_aws, monkeypatch):
    monkeypatch.setenv("FAKE_AWS_MODE", "fail")
    with pytest.raises(KubeconfigError) as exc:
        run_aws(["eks", "list-clusters"])
    assert str(exc.value) == "An error occurred (AccessDenied) when calling ListClusters"
    assert exc.value.retryable


def test_run_aws_silent_failure_names_exit_code(fake_aws, monkeypatch):
    monkeypatch.setenv("FAKE_AWS_MODE", "silent")
    with pytest.raises(KubeconfigError, match="exit 3"):
        run_aws(["eks", "list-clusters"])


def test_run_aws_invalid_json_not_retryable(fake_aws, monkeypatch):
    monkeypatch.setenv("FAKE_AWS_MODE", "badjson")
    with pytest.raises(KubeconfigError, match="invalid JSON") as exc:
        run_aws(["eks", "list-clusters"])
    assert not exc.value.retryable


def test_run_aws_timeout_is_retryable(fake_aws, monkeypatch):
    monkeypatch.setenv("FAKE_AWS_MODE", "slow")
    monkeypatch.setattr(kubeconfig, "CALL_TIMEOUT_S", 0.3)
    with pytest.raises(KubeconfigError, match="timed out") as exc:
        run_aws(["eks", "list-clusters"])
    assert exc.value.retryable


def test_run_aws_missing_cli_not_retryable(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(KubeconfigError, match="not installed") as exc:
        run_aws(["eks", "list-clusters"])
    assert not exc.value.retryable


# --- start and the startup hook ----------------------------------------------


def test_start_returns_before_discovery_and_writes_when_done(home):
    release = threading.Event()
    entered = threading.Event()
    base = FakeRunner({"dev": ["main"]})

    def blocking(args):
        entered.set()
        assert release.wait(10)
        return base(args)

    thread = kubeconfig.start(["dev"], REGION, home=home, run=blocking)
    assert thread.daemon
    assert thread.name == "aws-kubeconfig"
    assert entered.wait(10)
    assert thread.is_alive()
    assert not _kube(home).exists()
    release.set()
    thread.join(10)
    assert not thread.is_alive()
    assert _kube(home).read_text() == render([_cluster("dev", "main")])


def test_start_end_to_end_with_fake_cli(home, fake_aws):
    thread = kubeconfig.start(["staging", "dev"], REGION, home=home)
    thread.join(30)
    doc = yaml.safe_load(_kube(home).read_text())
    assert [c["name"] for c in doc["contexts"]] == ["dev/main", "staging/main"]
    calls = sorted(fake_aws.read_text().splitlines())
    assert calls == sorted(
        [
            f"eks list-clusters --profile {p} --region {REGION} --output json"
            for p in ("dev", "staging")
        ]
        + [
            f"eks describe-cluster --name main --profile {p} --region {REGION} --output json"
            for p in ("dev", "staging")
        ]
    )


def test_start_logs_unexpected_errors(home, caplog, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(kubeconfig, "discover", boom)
    with caplog.at_level(logging.ERROR, logger=kubeconfig.__name__):
        kubeconfig.start(["dev"], REGION, home=home).join(10)
    assert "EKS kubeconfig generation failed" in caplog.text
    assert not (home / ".kube").exists()


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(kubeconfig, "start", lambda *a, **kw: calls.append((a, kw)))
    return calls


def test_startup_writes_aws_config_then_starts_discovery(home, use_settings, started):
    use_settings({"profiles": {"staging": "arn:aws:iam::1:role/r", "dev": "arn:aws:iam::2:role/r"}})
    startup.run()
    assert (home / ".aws" / "config").is_file()
    assert started == [((["dev", "staging"], "eu-west-1"), {})]


def test_startup_passes_configured_region(home, use_settings, started):
    use_settings({"region": "us-east-1", "profiles": {"dev": "arn:aws:iam::2:role/r"}})
    startup.run()
    assert started == [((["dev"], "us-east-1"), {})]


@pytest.mark.parametrize("profiles", [None, {}])
def test_startup_without_profiles_starts_nothing(home, use_settings, started, profiles):
    use_settings({"profiles": profiles})
    startup.run()
    assert started == []
    assert not (home / ".aws").exists()


def test_startup_aws_config_error_propagates_without_discovery(home, use_settings, started):
    use_settings({"profiles": {"bad name": "arn"}})
    with pytest.raises(profiles_module.AwsProfilesError):
        startup.run()
    assert started == []


def test_manifest_hook_is_startup_run():
    manifest = yaml.safe_load((Path(startup.__file__).parent / "plugin.yaml").read_text())
    assert manifest["hooks"]["startup"] == "archie_plugins.aws.startup:run"


def _kubeconfig_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "aws-kubeconfig"]


def test_startup_returns_while_aws_blocks(home, use_settings, fake_aws, monkeypatch, tmp_path):
    gate = tmp_path / "gate"
    monkeypatch.setenv("FAKE_AWS_MODE", "gate")
    monkeypatch.setenv("FAKE_AWS_GATE", str(gate))
    use_settings({"profiles": {"dev": "arn:aws:iam::2:role/r"}})
    startup.run()
    (thread,) = _kubeconfig_threads()
    assert thread.daemon
    assert thread.is_alive()
    assert not _kube(home).exists()
    gate.touch()
    thread.join(30)
    doc = yaml.safe_load(_kube(home).read_text())
    assert [c["name"] for c in doc["contexts"]] == ["dev/main"]
