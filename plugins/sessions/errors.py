"""Typed errors for the sessions plugin; the runner reports them without a traceback."""

from archie_agent.exec.plugin import ToolError


class SessionsError(ToolError):
    """Base class for sessions plugin errors."""


class SessionsInputError(SessionsError):
    """An argument is invalid, or a session ID prefix matches more than one session."""


class SessionsNotFoundError(SessionsError):
    """No session log matches, or the log can't be read."""


class SessionsPolicyError(SessionsError):
    """Reads are disabled by the plugin's tool policy."""
