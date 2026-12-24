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

## Decisions

No interview questions: the user accepted the design in conversation before invoking build-it.

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How clusters are found | Discover at startup (`list-clusters` per profile, `describe-cluster` per hit) | Cluster list in settings; agent runs `update-kubeconfig` per session; lazy `kubectl` wrapper | Endpoint and CA need `DescribeCluster` anyway, so a list saves nothing; user wants no list and no per-call hoops; a wrapper misses `helm`/SDK readers | user (conversation) |
| D2 | When discovery runs | Daemon thread started by the startup hook; the hook returns at once | Synchronous in the hook | The hook runs on the agent's event loop; `credential-process` needs that loop to answer `$ARCHIE_AGENT_SOCKET`, so a synchronous scan would stall or time out | self |
| D3 | How AWS is called | `aws` CLI subprocess (`--profile`, `--region`, `--output json`) | boto3 | The CLI shares `~/.aws/cli/cache` role credentials with the `aws eks get-token` calls kubectl makes later; it is what the kubeconfig's exec plugin uses, so one path is tested | self |
| D4 | Regions scanned | The plugin's `region` setting only | New `eks_regions` setting; all regions | All known clusters are in eu-west-1; all regions is about 170 calls; fallback `update-kubeconfig --region` covers others. Setting is a follow-up | self |
| D5 | Context and entry names | Context `<profile>/<cluster>`; cluster and user entries named by cluster ARN | Cluster name only; profile only | Names show the account like the profile names do; ARN entries match what `aws eks update-kubeconfig` writes, so the fallback replaces entries instead of duplicating them | user (conversation) |
| D6 | Default context | No `current-context` | First or sorted-first cluster | A default would silently send bare `kubectl` to an arbitrary cluster, possibly production | user (conversation) |
| D7 | When `~/.kube` is mounted or `~/.kube/config` is not ours | Skip and log a warning; the agent starts | Stop the agent like `~/.aws/config` does | kubeconfig is additive; a user's own kube setup shouldn't block sessions. The check runs in the background thread, which can't stop startup anyway | self |
| D8 | When discovery finds nothing or every profile fails | Write no file; log | Write an empty kubeconfig | An empty kubeconfig adds nothing, and a missing file tells the agent (via the skill) to use the fallback | self |
| D9 | Transient failures | One retry per profile's `list-clusters` after 5 s | No retry; retry everything | Covers `credential-process` hitting the socket while the lifespan is still busy right after the hook; describe calls only follow a successful list | self |
| D10 | Code location | New `plugins/aws/kubeconfig.py`; new hook `plugins/aws/startup.py:run` calling `profiles.write_config()` then `kubeconfig.start(...)` | Add the thread to `write_config` | Keeps `write_config` tests free of background subprocesses; one hook per manifest | self |
| D11 | Shared write/refusal code | Generalise `profiles._check_overwritable` and `_atomic_write` with a header and label, used by both files | Copy them into `kubeconfig.py` | Same refusal and permission rules for both generated files; copies would drift | self |
| D12 | kubectl in the image | Pin minor `KUBECTL_MINOR=1.35` (ARG), latest patch from `stable-1.35.txt`, verify `.sha256` | Latest stable; apt repo | Kubernetes supports ±1 minor skew; the Go block in `Dockerfile` uses the same pin-and-verify pattern | self |

## Requirements

- MUST, when `plugins.aws.settings.profiles` is non-empty, start discovery in the background and
  return from the startup hook without waiting for any AWS call.
  - AC: `startup.run()` returns while a fake `aws` that blocks is still running; the thread is a
    daemon.
- MUST, for each configured profile, list EKS clusters in the plugin region and describe each
  one, using the `aws` CLI with that profile.
  - AC: a fake `aws` on `PATH` records `eks list-clusters --profile P --region R --output json` and
    `eks describe-cluster --name N --profile P --region R --output json` for each profile/cluster.
- MUST write `~/.kube/config` (dir 0700, file 0600, atomic replace) with, per cluster: a context
  `<profile>/<cluster>`, a cluster entry (ARN name, `server` = endpoint,
  `certificate-authority-data` = CA data) and a user entry whose exec runs
  `aws --region R eks get-token --cluster-name N --output json` with `AWS_PROFILE=<profile>`;
  contexts sorted by name; no `current-context`; first line the generated header.
  - AC: unit test on the rendered YAML; when kubectl is installed,
    `kubectl config get-contexts -o name --kubeconfig <file>` lists the contexts.
  - AC: real run in this container: `kubectl --context dev/eks-dev-main get ns` succeeds.
- MUST skip, with a logged warning and no file change, when `~/.kube` or `~/.kube/config` is a
  mount point or an existing `~/.kube/config` does not start with the generated header.
  - AC: tests for each case leave the existing file byte-identical.
- MUST skip a profile whose calls fail (non-zero exit, timeout, bad JSON) and a cluster without an
  `https://` endpoint or CA data, still writing the clusters that worked; write no file when none
  worked.
  - AC: tests with one failing profile and one incomplete cluster; test with all failing.
- MUST retry a failed `list-clusters` once after a delay (5 s; injectable in tests).
  - AC: a fake that fails the first call and succeeds the second yields the cluster.
- MUST NOT start discovery when there are no profiles, and MUST NOT read credentials or
  environment directly (`tests/test_plugin_layout.py`).
  - AC: `startup.run()` with no profiles starts no thread; layout test passes.
- MUST install kubectl in the agent image, pinned to minor 1.35 and checksum-verified.
  - AC: the `Dockerfile` block's commands, run here with `TARGETARCH=arm64`, verify the checksum
    and `kubectl version --client` prints v1.35.x (done during discovery: v1.35.12).
- MUST document the behaviour: the `aws-agent-access` skill (EKS usage, `--context`, the
  fallback, failures), `plugins/aws/README.md`, `docs/plugins.md` startup-hooks paragraph, and
  `kubectl` in the tool lists of `persona/prompts/environment.md` and `docs/system-prompt.md`.
  - AC: `tests/test_skills.py`, `tests/test_plugin_layout.py` and the persona prompt row pass.

Out of scope: other regions (D4), an opt-out setting, refreshing the kubeconfig mid-session,
Kubernetes RBAC changes, any write access.

## Design

### Overview

The AWS startup hook writes `~/.aws/config` as today, then starts a daemon thread that lists and
describes EKS clusters in each profile through the `aws` CLI and atomically writes
`~/.kube/config` with one context per cluster. kubectl authenticates through
`aws eks get-token` with the profile, so tokens come from the same role chain and refresh with
host logins.

### Code structure

- `plugins/aws/startup.py` (new): `run()`, the manifest hook. Calls `profiles.write_config()`;
  if it returned a path, reads `profiles` and `region` from `context().settings` and calls
  `kubeconfig.start(sorted(profiles), region)`.
- `plugins/aws/kubeconfig.py` (new):
  - `Cluster` dataclass: `profile`, `name`, `arn`, `endpoint`, `ca_data`, `region` (all str).
  - `discover(profiles, region, *, run=_aws, retry_delay=5.0) -> list[Cluster]`: per profile in a
    `ThreadPoolExecutor` (max 8 workers).
  - `render(clusters) -> str`: header + `yaml.safe_dump(..., sort_keys=False)`.
  - `write(clusters, home: Path) -> Path | None`: refusal checks (skip + warn), atomic write.
  - `start(profiles, region, *, home=None) -> threading.Thread`: daemon thread named
    `aws-kubeconfig` running discover then write; logs and swallows every exception.
  - `_aws(args) -> dict`: `subprocess.run(["aws", *args, "--output", "json"], capture_output=True,
    text=True, timeout=30)`; raises `KubeconfigError` with the first stderr line (max 200 chars).
- `plugins/aws/profiles.py`: `_check_overwritable(target, header, label)` and
  `_atomic_write(target, text)` generalised; messages for `~/.aws` unchanged.
- `plugins/aws/plugin.yaml`: `hooks.startup` → `archie_plugins.aws.startup:run`; summary mentions
  EKS.
- `plugins/aws/tests/test_aws_kubeconfig.py` (new). Follow `test_aws_profiles.py` fixtures
  (`home`, `use_settings`).
- `Dockerfile`: kubectl block after the AWS CLI block.

### Error handling

| Failure | Response |
|---|---|
| `aws` missing, non-zero exit, 30 s timeout, invalid JSON on `list-clusters` | retry once after `retry_delay`; then log warning naming the profile and the first stderr line; skip profile |
| Same on `describe-cluster` | log warning naming profile/cluster; skip cluster |
| Cluster without `https://` endpoint or CA data (e.g. CREATING) | log info; skip cluster |
| No clusters at all | log info; write nothing |
| `~/.kube` mounted, `~/.kube/config` mounted or not generated | log warning; write nothing |
| Any other exception in the thread | log exception; thread ends; agent unaffected |

### Non-functional

- Security: the kubeconfig holds no secrets (endpoint, CA, exec command); values go through
  `yaml.safe_dump`, so API strings can't inject keys. Profile names are already validated by
  `profiles.render_config`. Logs never include stdout of AWS calls.
- Cost: one `list-clusters` per profile and one `describe-cluster` per cluster per session
  (10 + 6 calls today), off the startup path.

## Milestones

### [ ] M1 — Generated kubeconfig from background discovery

- **Approach:** add `kubeconfig.py`, `startup.py`, generalise the two helpers in `profiles.py`,
  switch the manifest hook, add the kubectl `Dockerfile` block. Follow `profiles.py` for write
  rules and `tests/test_aws_profiles.py` for fixtures. Use a fake `aws` bash script on `PATH`
  (via `monkeypatch.setenv("PATH", ...)` in tests only) to exercise `_aws` and `start`, and an
  injected `run` for `discover` cases. ⚠️ Wait on the thread with `join(timeout)`, no sleeps.
- **Test seam:** `startup.run()`, `kubeconfig.discover/render/write/start`.
- **Edge cases:** as in Error handling.
- **Deliverable:** a session with profiles gets `~/.kube/config` with one context per cluster.
- **Verify:** `scripts/dev test plugins/aws/tests tests/test_plugin_layout.py tests/test_skills.py
  tests/test_plugin_manifest.py` passes; ruff clean; then, in this container, run `discover` +
  `write` with the real profiles into a temp HOME and `kubectl --kubeconfig <file> --context
  dev/eks-dev-main get ns` lists namespaces.
- **Outcome:**

### [ ] M2 — Skill and docs

- **Approach:** add an EKS section and failure rows to
  `plugins/aws/skills/aws-agent-access/SKILL.md` (and its description); update
  `plugins/aws/README.md`, `docs/plugins.md` startup-hooks paragraph,
  `persona/prompts/environment.md` and `docs/system-prompt.md` tool lists. Avoid the
  `FORBIDDEN_READS` strings in plugin `.md` files.
- **Test seam:** the skill and prompt tests.
- **Deliverable:** agents know to use `kubectl --context <profile>/<cluster>` and the fallback.
- **Verify:** `scripts/dev test tests/test_skills.py tests/test_plugin_layout.py
  tests/test_prompt.py tests/test_prompt_structured.py tests/test_prompt_subagent.py
  tests/test_agents.py tests/test_environment.py tests/test_kiro_agent_files.py plugins/aws/tests`
  passes.
- **Outcome:**

## Deviations

## Risks

- The Docker image build is not run here (no Docker); only the kubectl block's commands are
  verified in this container.
- If the agent's lifespan stays busy for more than about 10 s after the hook, the first
  `list-clusters` and its retry could both time out at the socket; those profiles are skipped and
  the skill's fallback applies.

## Review

## Outcome

PR: pending

## Follow-ups

- Optional `eks_regions` setting if clusters appear outside the plugin region.
