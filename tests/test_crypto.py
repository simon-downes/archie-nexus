"""The credentials key and AES-256-GCM box (plan 101 D3-D6, D9)."""

from __future__ import annotations

import base64
import hashlib

import pytest
from archie_orchestrator import crypto
from archie_orchestrator.crypto import (
    DecryptError,
    KeyFormatError,
    SecretBox,
    credential_aad,
    generate_key,
    is_encrypted,
    key_id,
    oauth_client_aad,
    parse_key,
    totp_aad,
)


@pytest.fixture(autouse=True)
def _no_credentials_key():
    """These tests start from the no-key state (plan 101): no key loaded."""
    from archie_orchestrator import crypto

    crypto.set_key(None)


KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
AAD = credential_aad("jira")


def test_generated_keys_are_43_base64url_characters_of_32_random_bytes():
    text = generate_key()
    assert len(text) == 43
    assert set(text) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert len(parse_key(text)) == 32
    assert generate_key() != text


def test_parse_key_accepts_surrounding_whitespace():
    text = crypto.format_key(KEY)
    assert parse_key(f"  {text}\n") == KEY


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not a key",
        crypto.format_key(KEY)[:-1],  # 42 characters
        crypto.format_key(KEY) + "A",  # 44 characters
        crypto.format_key(bytes(31)),
        crypto.format_key(bytes(33)),
        base64.urlsafe_b64encode(KEY).decode(),  # padded
        base64.b64encode(bytes([0xFB] * 32)).decode().rstrip("="),  # '+' and '/'
        crypto.format_key(KEY)[:-1] + "B",  # non-canonical trailing bits
    ],
)
def test_parse_key_rejects_anything_else(text):
    with pytest.raises(KeyFormatError):
        parse_key(text)


def test_key_id_is_the_first_16_hex_of_a_prefixed_sha256():
    expected = hashlib.sha256(b"archie-key-id:" + KEY).hexdigest()[:16]
    assert key_id(KEY) == expected
    assert key_id(OTHER_KEY) != expected


def test_round_trip_and_format():
    box = SecretBox(KEY)
    value = box.encrypt('{"api_token": "s3cret"}', AAD)
    version, value_key_id, body = value.split(".")
    assert (version, value_key_id) == ("v1", key_id(KEY))
    assert "s3cret" not in value and "=" not in body
    assert is_encrypted(value)
    assert box.decrypt(value, AAD) == '{"api_token": "s3cret"}'


def test_two_encryptions_of_one_value_differ():
    box = SecretBox(KEY)
    first, second = box.encrypt("same", AAD), box.encrypt("same", AAD)
    assert first != second
    assert box.decrypt(first, AAD) == box.decrypt(second, AAD) == "same"


def test_a_different_key_fails():
    value = SecretBox(KEY).encrypt("secret", AAD)
    with pytest.raises(DecryptError):
        SecretBox(OTHER_KEY).decrypt(value, AAD)


def test_a_different_key_with_a_forged_key_id_still_fails():
    value = SecretBox(KEY).encrypt("secret", AAD)
    forged = value.replace(key_id(KEY), key_id(OTHER_KEY), 1)
    with pytest.raises(DecryptError):
        SecretBox(OTHER_KEY).decrypt(forged, AAD)


def test_flipping_one_character_fails():
    box = SecretBox(KEY)
    value = box.encrypt("secret", AAD)
    prefix_len = len("v1.") + 16 + 1
    for index in (prefix_len, prefix_len + 5, len(value) - 2):
        flipped = value[:index] + ("A" if value[index] != "A" else "B") + value[index + 1 :]
        with pytest.raises(DecryptError):
            box.decrypt(flipped, AAD)


def test_credential_associated_data_names_only_the_provider():
    """Plan 104 D6: no scope or owner is left to bind."""
    assert credential_aad("jira") == "credential|jira"


def test_a_value_moved_to_another_place_fails():
    box = SecretBox(KEY)
    value = box.encrypt("secret", AAD)
    for other in (
        credential_aad("slack"),  # another provider
        oauth_client_aad("jira"),  # another table
        totp_aad("alice"),
    ):
        with pytest.raises(DecryptError):
            box.decrypt(value, other)


@pytest.mark.parametrize(
    "value", ["JBSWY3DPEHPK3PXP", "v1.", "v1.abc", "v2.x.y", "v1.0123456789abcdef.!!!"]
)
def test_plaintext_and_malformed_values_fail(value):
    with pytest.raises(DecryptError):
        SecretBox(KEY).decrypt(value, AAD)


def test_base32_totp_secrets_are_not_encrypted_values():
    assert not is_encrypted("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP")


def test_the_holder_loads_and_clears_the_key():
    assert crypto.box() is None
    crypto.set_key(KEY)
    box = crypto.box()
    assert box is not None and box.key_id == key_id(KEY)
    assert box.decrypt(SecretBox(KEY).encrypt("x", AAD), AAD) == "x"
    crypto.set_key(None)
    assert crypto.box() is None
