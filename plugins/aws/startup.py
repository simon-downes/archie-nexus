"""AWS startup hook: write ``~/.aws/config``, then start EKS kubeconfig discovery.

The hook returns as soon as ``~/.aws/config`` is written; ``kubeconfig.start`` builds
``~/.kube/config`` on a background thread (see ``kubeconfig``).
"""

from __future__ import annotations

from archie_agent.exec.plugin import context
from archie_plugins.aws import kubeconfig, profiles

__all__ = ["run"]


def run() -> None:
    """Write the AWS profiles; with profiles, start EKS discovery in the background."""
    if profiles.write_config() is None:
        return
    settings = context().settings
    region = settings.get("region")
    kubeconfig.start(
        sorted(settings["profiles"]), profiles.DEFAULT_REGION if region is None else region
    )
