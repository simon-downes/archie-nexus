"""Redact credentials from text returned to the model (CI log output, step commands).

:class:`Redactor` replaces the configured CircleCI token and common credential-bearing
patterns in a complete string. :class:`StreamRedactor` applies the same rules to text that
arrives in arbitrary chunks. It holds back a bounded carry-over window so a secret that
crosses a chunk or window boundary is still seen whole, and it never holds more than a
fixed amount of text, so memory stays bounded however large the log is.

Patterns are deliberately bounded or anchored so they cannot backtrack quadratically on
long runs of token-like characters.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

REDACTED = "[REDACTED]"
REDACTED_KEY = "[REDACTED PRIVATE KEY]"

# Text kept unreleased after each chunk so a secret straddling the end is matched whole.
OVERLAP = 4096
# Upper bound on text held while waiting for a match that keeps growing.
MAX_HOLD = 65536

_PEM_OPEN_SRC = r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
_PEM_CLOSE_SRC = r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
_PEM = re.compile(rf"{_PEM_OPEN_SRC}[\s\S]*?{_PEM_CLOSE_SRC}")
_PEM_OPEN = re.compile(_PEM_OPEN_SRC)
_PEM_CLOSE = re.compile(_PEM_CLOSE_SRC)
# Enough to see a closing marker split across two windows while skipping a key body.
_CLOSE_KEEP = 128

_KEYWORD = r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)"

# (pattern, replacement) in application order. The configured token is applied first.
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_PEM, REDACTED_KEY),
    (re.compile(r"(?i)\b(Bearer)([ \t]+)[A-Za-z0-9._~+/=-]{8,}"), rf"\1\2{REDACTED}"),
    # JWT-like: base64url header starting {" , a payload and a (possibly empty) signature.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"), REDACTED),
    # AWS access key IDs.
    (re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|AIPA)[A-Z0-9]{16}\b"), REDACTED),
    # GitHub tokens (classic, OAuth, user/server/refresh and fine-grained).
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})"), REDACTED),
    # CircleCI personal and project tokens.
    (re.compile(r"\bCCI(?:PAT|PRJ)_[A-Za-z0-9_]{20,}"), REDACTED),
    # Slack tokens.
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), REDACTED),
    # Credentials embedded in a URL: scheme://user:password@host or scheme://token@host.
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,31}://)[^\s/?#@]{1,512}@"), rf"\g<1>{REDACTED}@"),
    # name=value / name: value / "name": "value" where the name looks like a secret.
    (
        re.compile(
            rf"(?i)\b([A-Za-z0-9_.-]{{0,40}}{_KEYWORD}[A-Za-z0-9_.-]{{0,40}})"
            r"([\"']?[ \t]*[:=][ \t]*[\"']?)(?!\[REDACTED)[^\s\"'&;,]{6,}"
        ),
        rf"\1\2{REDACTED}",
    ),
)


def _secret_pattern(secret: str | None) -> tuple[re.Pattern[str], str] | None:
    secret = (secret or "").strip()
    return (re.compile(re.escape(secret)), REDACTED) if secret else None


class Redactor:
    """Redact the configured token and common credential patterns from a complete string."""

    def __init__(self, secret: str | None = None):
        configured = _secret_pattern(secret)
        self.patterns = ((configured,) if configured else ()) + _PATTERNS

    def redact(self, text: str) -> str:
        for pattern, replacement in self.patterns:
            text = pattern.sub(replacement, text)
        # An unterminated private key block is redacted to the end of the text.
        opened = _PEM_OPEN.search(text)
        if opened:
            text = text[: opened.start()] + REDACTED_KEY
        return text

    def spans(self, text: str) -> Iterator[tuple[int, int]]:
        """Spans a match could still grow beyond the end of ``text`` (see StreamRedactor)."""
        for pattern, _ in self.patterns:
            for match in pattern.finditer(text):
                yield match.start(), match.end()
        complete = [m.span() for m in _PEM.finditer(text)]
        for opened in _PEM_OPEN.finditer(text):
            if not any(start <= opened.start() < end for start, end in complete):
                # An unterminated key block extends past the end of the text.
                yield opened.start(), len(text) + 1


def redact(text: str, secret: str | None = None) -> str:
    """Redact ``text`` in one pass."""
    return Redactor(secret).redact(text)


class StreamRedactor:
    """Redact text fed in chunks, releasing it only when no later chunk can change a match.

    ``feed`` returns redacted text that is safe to release; ``finish`` flushes the rest.
    Unreleased text never exceeds ``overlap`` plus the largest chunk, except while an
    unterminated match keeps growing, where it is capped at ``max_hold`` characters. A
    private key block longer than that is dropped as it streams past.
    """

    def __init__(
        self, secret: str | None = None, *, overlap: int = OVERLAP, max_hold: int = MAX_HOLD
    ):
        self._redactor = Redactor(secret)
        # The window must be able to hold a whole configured token plus a one-character start.
        self._overlap = max(overlap, len((secret or "").strip()) + 1)
        self._max_hold = max(max_hold, self._overlap)
        self._pending = ""
        self._skipping = False

    @property
    def pending(self) -> int:
        """Number of characters currently held back."""
        return len(self._pending)

    def feed(self, text: str) -> str:
        self._pending += text
        return self._release(final=False)

    def finish(self, text: str = "") -> str:
        self._pending += text
        return self._release(final=True)

    def _release(self, *, final: bool) -> str:
        window = self._pending
        if self._skipping:
            closed = _PEM_CLOSE.search(window)
            if not closed:
                self._pending = "" if final else window[-_CLOSE_KEEP:]
                return ""
            self._skipping = False
            window = window[closed.end() :]
        if not final and len(window) <= self._overlap:
            self._pending = window
            return ""
        cut = len(window) if final else self._safe_cut(window)
        head, self._pending = window[:cut], window[cut:]
        released = self._redactor.redact(head)
        if not final and _PEM_OPEN.search(_PEM.sub("", head)):
            # Forced out in the middle of a key block: drop the rest of it as it arrives.
            self._skipping = True
        return released

    def _safe_cut(self, window: str) -> int:
        """Largest index such that no match straddles it or can still grow past the end."""
        size = len(window)
        cut = size - self._overlap
        spans = list(self._redactor.spans(window))
        while True:
            moved = min([cut, *(s for s, e in spans if s < cut < e)])
            if moved == cut:
                break
            cut = moved
        if size - cut > self._max_hold:
            cut = size - self._overlap
        return cut
