# 136 — EKS kubeconfig for agent containers

Status: planning
Branch: build-it/136-eks-kubeconfig (base: main @ 6c64ec8)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/136-eks-kubeconfig

## Objective

The AWS roles in `plugins.aws.settings.profiles` can now reach the EKS clusters, but agent
containers have no kubectl and no kubeconfig. When done, every session with AWS profiles has
kubectl installed and a generated `~/.kube/config` with one context per EKS cluster found in
those accounts, built in the background at startup without a cluster list in config and without
a host-mounted file.

## Context

User's words: "access is to all clusters, present and future so avoiding an explicit list would
be ideal but also not keen on having to scan every account on session start", and "want to avoid
agents having to jump through hoops when calling kubectl". The user accepted the proposed design:
background discovery from the startup hook, contexts named `<profile>/<cluster>`, no
`current-context`, the same safety rules as `~/.aws/config`, kubectl in the image, and a skill
section with `aws eks update-kubeconfig` as the fallback.

Facts found during discovery (from this container, eu-west-1):

- 10 role profiles; 6 have one EKS cluster each (dev, staging, production, internal-services,
  jigsaw-dev, jigsaw-production). Parallel `list-clusters` over all profiles took about 2 s.
- All six endpoints are private-only but reachable from the container (10.130.x.x). With an
  `aws eks get-token --profile dev` token, `GET /api/v1/namespaces` returned 200 and
  `GET /api/v1/secrets` returned 403.
- A kubeconfig context needs each cluster's endpoint and CA data, which only
  `eks:DescribeCluster` returns.
- `plugins/aws/profiles.py:write_config` is the plugin's startup hook (`plugin.yaml`
  `hooks.startup`). `agent/src/archie_agent/exec/plugin_loader.py:run_startup_hooks` calls hooks
  synchronously from the agent's async lifespan (`agent/src/archie_agent/app.py`), so a hook that
  blocked on the `aws` CLI would block the event loop that serves `$ARCHIE_AGENT_SOCKET`, which
  `bin/credential-process` needs. Discovery must run on a background thread.
- Plugin code must not read `os.environ`/`getenv` or credentials directly
  (`tests/test_plugin_layout.py` `FORBIDDEN_READS`, which also scans `.md`/`.yaml` in the plugin).
- PyYAML is a dependency of `archie-shared` (in the agent venv). kubectl is not in the image
  (`Dockerfile`); `https://dl.k8s.io/release/stable-1.35.txt` plus the published `.sha256` gave
  v1.35.12 and verified on arm64. The clusters run 1.35.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`,
  `shellcheck` on changed shell scripts
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (`scripts/dev test plugins/aws/tests tests/test_plugin_layout.py
  tests/test_skills.py tests/test_plugin_manifest.py`: 223 passed; ruff check and format clean)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`,
  `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)
