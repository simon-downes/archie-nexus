"""Google plugin test fixtures (D16: fakes are a top-level module, not a pytest plugin)."""

from google_fakes import (  # noqa: F401
    google_context_installed,
    google_settings,
    policy,
    temp_root,
)
