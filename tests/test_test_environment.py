"""The suite doesn't see the environment of the Archie session it runs in (plan 103).

A session container exports ``ARCHIE_BACKEND``, ``ARCHIE_SESSION_ID`` and other
``ARCHIE_*`` variables, and code reads some of them and a few provider keys as
fallbacks. The root ``conftest.py`` strips them at import, so neither a test nor a
subprocess it starts sees them.
"""

import json
import os
import subprocess
import sys

# Set for every test by the root conftest (the plugin and persona pins) and its fixtures.
ALLOWED_ARCHIE = {
    "ARCHIE_PLUGINS_DIR",
    "ARCHIE_PERSONA_DIR",
    "ARCHIE_HOME_DIR",
    "ARCHIE_AGENT_SOCKET",
}
STRIPPED_KEYS = {"KIRO_API_KEY", "OPENAI_API_KEY"}


def _leaks(names) -> set[str]:
    return {n for n in names if n.startswith("ARCHIE_")} - ALLOWED_ARCHIE | (
        STRIPPED_KEYS & set(names)
    )


def test_a_test_sees_no_session_variables():
    assert _leaks(os.environ) == set()


def test_a_subprocess_sees_no_session_variables():
    out = subprocess.run(
        [sys.executable, "-c", "import json, os; print(json.dumps(sorted(os.environ)))"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    assert _leaks(json.loads(out)) == set()
