"""The credentials key and the AES-256-GCM box that encrypts secrets in ``archie.db`` (plan 101).

The key is 32 random bytes, shown to the user once as unpadded base64url (43 characters)
and supplied at each start (D6, D8); it is never stored. A value is encrypted with a
random 96-bit nonce and associated data naming its place (D3, D5), and stored as text:
``v1.<key_id>.<base64url(nonce + ciphertext)>`` (D4). Base32 TOTP secrets never contain
``.``, so a stored value that doesn't start ``v1.`` is legacy plaintext.

The loaded key lives in a module-level holder (D9): ``archie serve`` (or the key setup
page) calls :func:`set_key`, and readers call :func:`box`, which is None while no key is
loaded.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import secrets
from typing import Final, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES: Final = 32
NONCE_BYTES: Final = 12
VERSION: Final = "v1"
KEY_ENV: Final = "ARCHIE_CREDENTIALS_KEY"
"""The environment variable ``archie serve`` reads the key from (D8)."""

KEY_CHECK_AAD: Final = "key_check"
"""Associated data of the stored key check value (D7)."""

_KEY_ID_PREFIX: Final = b"archie-key-id:"


class KeyFormatError(ValueError):
    """The text isn't a credentials key: 43 base64url characters encoding 32 bytes."""


class DecryptError(Exception):
    """A value can't be decrypted: another key, modified, moved, or not a ``v1`` value."""


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    """Strict unpadded base64url; raises ``binascii.Error`` or ``ValueError``."""
    if not text.isascii() or "=" in text:
        raise ValueError("not unpadded base64url")
    padded = text + "=" * (-len(text) % 4)
    data = base64.b64decode(padded, altchars=b"-_", validate=True)
    if _b64encode(data) != text:
        # Non-canonical trailing bits: two texts must not name one key.
        raise ValueError("not canonical base64url")
    return data


def generate_key() -> str:
    """A new random key as shown to the user: 43 base64url characters (D6)."""
    return format_key(secrets.token_bytes(KEY_BYTES))


def format_key(key: bytes) -> str:
    """The key bytes as shown to the user: unpadded base64url."""
    return _b64encode(key)


def parse_key(text: str) -> bytes:
    """The 32 key bytes of a key as typed or pasted; surrounding whitespace is ignored.

    Raises:
        KeyFormatError: If the text isn't 43 base64url characters encoding 32 bytes.
    """
    text = text.strip()
    try:
        key = _b64decode(text)
    except (binascii.Error, ValueError):
        raise KeyFormatError("not a credentials key") from None
    if len(key) != KEY_BYTES:
        raise KeyFormatError("not a credentials key")
    return key


def key_id(key: bytes) -> str:
    """The key's ID: the first 16 hex characters of SHA-256 over ``archie-key-id:`` + key."""
    return hashlib.sha256(_KEY_ID_PREFIX + key).hexdigest()[:16]


def is_encrypted(value: str) -> bool:
    """Whether a stored value is an encrypted ``v1`` value rather than legacy plaintext."""
    return value.startswith(VERSION + ".")


def credential_aad(scope: Literal["SYSTEM", "USER"], owner_id: str, provider: str) -> str:
    """Associated data of a ``credentials`` row's secret (D5); ``owner_id`` is '' for SYSTEM."""
    return f"credential|{scope}|{owner_id}|{provider}"


def oauth_client_aad(provider: str) -> str:
    """Associated data of an ``oauth_clients`` row's client secret (D5)."""
    return f"oauth_client|{provider}"


def totp_aad(user_id: str) -> str:
    """Associated data of a user's TOTP secret (D5)."""
    return f"totp|{user_id}"


class SecretBox:
    """Encrypts and decrypts text values with one key (AES-256-GCM, D3-D5)."""

    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise KeyFormatError("a credentials key is 32 bytes")
        self._aead = AESGCM(key)
        self.key_id = key_id(key)

    def encrypt(self, plaintext: str, aad: str) -> str:
        """``v1.<key_id>.<base64url(nonce + ciphertext)>`` of ``plaintext`` bound to ``aad``."""
        nonce = secrets.token_bytes(NONCE_BYTES)
        sealed = self._aead.encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
        return f"{VERSION}.{self.key_id}.{_b64encode(nonce + sealed)}"

    def decrypt(self, value: str, aad: str) -> str:
        """The plaintext of a value from :meth:`encrypt` with the same ``aad``.

        Raises:
            DecryptError: If the value isn't a ``v1`` value for this key, was modified, or
                was encrypted with other associated data.
        """
        version, _, rest = value.partition(".")
        value_key_id, _, body = rest.partition(".")
        if version != VERSION or not body:
            raise DecryptError("not an encrypted value")
        if not secrets.compare_digest(value_key_id, self.key_id):
            raise DecryptError("encrypted with another key")
        try:
            data = _b64decode(body)
        except (binascii.Error, ValueError):
            raise DecryptError("malformed encrypted value") from None
        if len(data) <= NONCE_BYTES:
            raise DecryptError("malformed encrypted value")
        try:
            plaintext = self._aead.decrypt(
                data[:NONCE_BYTES], data[NONCE_BYTES:], aad.encode("utf-8")
            )
        except InvalidTag:
            raise DecryptError("value does not decrypt with this key and place") from None
        try:
            return plaintext.decode("utf-8")
        except UnicodeDecodeError:
            raise DecryptError("decrypted value is not text") from None


# ---------------------------------------------------------------------------
# The key holder (D9)
# ---------------------------------------------------------------------------

_box: SecretBox | None = None


def set_key(key: bytes | None) -> None:
    """Load ``key`` into the process-wide holder, or clear it with None."""
    global _box
    _box = SecretBox(key) if key is not None else None


def box() -> SecretBox | None:
    """The box for the loaded key, or None while no key is loaded."""
    return _box
