"""Session contract — identity, persistence, and runtime descriptors.

Shared between CLI, agent, and future web client.
"""

from archie_shared.session.accounting import (
    scope_costs,
    scope_direct_costs,
    scope_inclusive_costs,
)
from archie_shared.session.descriptor import (
    TERMINAL_STATUSES,
    NameSource,
    SessionBackend,
    SessionDefaults,
    SessionDescriptor,
    SessionRecordStatus,
    StatusPayload,
)
from archie_shared.session.identity import (
    CONTAINER_PREFIX,
    SESSION_PATTERN,
    container_name,
    generate_session_id,
    parse_container_name,
    split_id,
)

__all__ = [
    "CONTAINER_PREFIX",
    "SESSION_PATTERN",
    "TERMINAL_STATUSES",
    "NameSource",
    "SessionBackend",
    "SessionDefaults",
    "SessionDescriptor",
    "SessionRecordStatus",
    "StatusPayload",
    "container_name",
    "generate_session_id",
    "parse_container_name",
    "scope_costs",
    "scope_direct_costs",
    "scope_inclusive_costs",
    "split_id",
]
