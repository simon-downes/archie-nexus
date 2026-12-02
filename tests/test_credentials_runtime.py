import pytest
from archie_shared.credentials.runtime import runtime_environment
from archie_shared.plugins.config import PluginAuthConfig, PluginConfig
from archie_shared.schemas import NexusConfig

from tests.credential_fakes import TEST_ADMIN_ID, credential_store, seed_credential


def _lookup(name, credential_type):
    """Typed credentials from the test's ``archie.db``, as the agent's cache returns them."""
    return credential_store().typed(name, TEST_ADMIN_ID)


def test_runtime_environment_projects_no_aws_credentials_by_default(monkeypatch, tmp_path):
    """aws is read per call by its credential_process; bedrock is never projected."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    seed_credential("aws", {"access_key_id": "AKIA", "secret_access_key": "secret"})
    seed_credential("bedrock", {"aws_access_key_id": "BEDROCK"})
    assert runtime_environment(NexusConfig(), _lookup) == {}


def test_runtime_environment_projects_aws_when_override_sets_env(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    seed_credential("aws", {"access_key_id": "AKIA", "secret_access_key": "secret"})
    seed_credential("bedrock", {"aws_access_key_id": "BEDROCK"})
    config = NexusConfig(plugins={"aws": PluginConfig(auth=PluginAuthConfig(set_env=True))})
    env = runtime_environment(config, _lookup)
    assert env == {"AWS_ACCESS_KEY_ID": "AKIA", "AWS_SECRET_ACCESS_KEY": "secret"}


def test_runtime_environment_projects_scalr_but_not_github(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    seed_credential("github", {"personal_token": "personal", "work_token": "work"})
    seed_credential("scalr", {"token": "scalr"})
    config = NexusConfig(
        plugins={"scalr": PluginConfig(settings={"hostname": "host", "account": "acct"})}
    )
    assert runtime_environment(config, _lookup) == {
        "SCALR_TOKEN": "scalr",
        "SCALR_HOSTNAME": "host",
        "SCALR_ACCOUNT": "acct",
    }


def test_runtime_environment_skips_unset_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    seed_credential("scalr", {"token": "scalr"})
    config = NexusConfig(plugins={"scalr": PluginConfig(settings={"hostname": "host"})})
    assert runtime_environment(config, _lookup) == {
        "SCALR_TOKEN": "scalr",
        "SCALR_HOSTNAME": "host",
    }


def test_runtime_environment_projects_cloudflare_token_and_account(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    seed_credential("cloudflare", {"api_token": "cf-token"})
    config = NexusConfig(plugins={"cloudflare": PluginConfig(settings={"account_id": "acct"})})
    assert runtime_environment(config, _lookup) == {
        "CLOUDFLARE_API_TOKEN": "cf-token",
        "CLOUDFLARE_ACCOUNT_ID": "acct",
    }


def test_runtime_environment_projects_cloudflare_token_without_account(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    seed_credential("cloudflare", {"api_token": "cf-token"})
    assert runtime_environment(NexusConfig(), _lookup) == {"CLOUDFLARE_API_TOKEN": "cf-token"}


def test_old_scalr_entry_with_hostname_fails_only_scalr(monkeypatch, tmp_path):
    """A pre-D9 stored scalr entry is rejected by name; other providers are unaffected."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    seed_credential("scalr", {"token": "t", "hostname": "h", "account": "a"})
    seed_credential("github", {"personal_token": "p"})
    assert _lookup("github", None).personal_token == "p"
    with pytest.raises(ValueError, match="'scalr'"):
        runtime_environment(NexusConfig(), _lookup)


def test_runtime_environment_rejects_invalid_override_mapping(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    config = NexusConfig(
        plugins={
            "github": PluginConfig(auth=PluginAuthConfig(env={"token": "GH_TOKEN"}, set_env=True))
        }
    )
    with pytest.raises(ValueError, match="unknown credential field"):
        runtime_environment(config, _lookup)
