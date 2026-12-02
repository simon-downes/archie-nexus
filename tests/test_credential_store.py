"""Tests for the legacy credential file reader (``credentials/store.py``, plan 101 D18).

Only ``store_path`` and ``load_store`` remain, to import ``credentials.yaml``; the
database store is tested in ``test_credential_db.py``.
"""

import os

import pytest
from archie_shared.credentials.store import load_store, store_path


def test_store_path_default(monkeypatch, tmp_path):
    """Default store path is ~/.nexus/credentials.yaml."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    assert store_path() == tmp_path / "credentials.yaml"


def test_load_store_missing_file(monkeypatch, tmp_path):
    """Missing file → empty dict."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    assert load_store() == {}


def test_load_store_empty_file(monkeypatch, tmp_path):
    """Empty YAML → empty dict."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "credentials.yaml").write_text("")
    assert load_store() == {}


def test_load_store_valid(monkeypatch, tmp_path):
    """Valid YAML loads correctly."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "credentials.yaml").write_text(
        "bedrock:\n  aws_access_key_id: AKIA123\n  aws_secret_access_key: secret\n"
    )
    result = load_store()
    assert result["bedrock"]["aws_access_key_id"] == "AKIA123"


def test_load_store_permission_warning(monkeypatch, tmp_path, capsys):
    """Warns to stderr if permissions are too permissive."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    cred_file = tmp_path / "credentials.yaml"
    cred_file.write_text("bedrock:\n  aws_access_key_id: test\n")
    os.chmod(cred_file, 0o644)
    load_store()
    captured = capsys.readouterr()
    assert "Warning" in captured.err
    assert "0644" in captured.err or "0o644" in captured.err


@pytest.mark.parametrize("text", ["bedrock: {aws_access_key_id: x\n", "- a\n- b\n"])
def test_load_store_rejects_invalid_yaml_and_non_mappings(monkeypatch, tmp_path, text):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "credentials.yaml").write_text(text)
    with pytest.raises(ValueError):
        load_store()
