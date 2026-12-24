# 136 — EKS kubeconfig for agent containers

Status: done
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
  `GET /api/v1/secrets` returned 403. `aws eks describe-cluster` succeeded for all six.
- A kubeconfig context needs each cluster's endpoint and CA data, which only
  `eks:DescribeCluster` returns.
- `plugins/aws/profiles.py:write_config` is the plugin's startup hook (`plugin.yaml`
  `hooks.startup`). `agent/src/archie_agent/exec/plugin_loader.py:run_startup_hooks` calls hooks
  synchronously from the agent's async lifespan (`agent/src/archie_agent/app.py`), so a hook that
  blocked on the `aws` CLI would block the event loop that serves `$ARCHIE_AGENT_SOCKET` (the
  local API is a nested uvicorn server entered in the same `lifespan`, `local_api.serve_local`),
  which `bin/credential-process` needs. Discovery must run on a background thread.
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
| D9 | Transient failures | One retry of a profile's `list-clusters` after 5 s, only on non-zero exit or timeout | No retry; retry every failure | Covers `credential-process` hitting the socket while the lifespan is still busy right after the hook; a missing `aws` or bad JSON won't fix itself; describe calls only follow a successful list | self |
| D10 | Code location | New `plugins/aws/kubeconfig.py`; new hook `plugins/aws/startup.py:run` calling `profiles.write_config()` then `kubeconfig.start(...)` | Add the thread to `write_config` | Keeps `write_config` tests free of background subprocesses; one hook per manifest | self |
| D11 | Shared write/refusal code | Generalise `profiles._check_overwritable` and `_atomic_write` with a header and label, used by both files | Copy them into `kubeconfig.py` | Same refusal and permission rules for both generated files; copies would drift | self |
| D12 | kubectl in the image | Pin minor `KUBECTL_MINOR=1.35` (ARG), latest patch from `stable-1.35.txt`, verify `.sha256` | Latest stable; apt repo | Kubernetes supports ±1 minor skew; the Go block in `Dockerfile` uses the same pin-and-verify pattern | self |
| D13 | Fallback for clusters not in the file | Skill: `aws eks update-kubeconfig --name N --profile P --alias P/N`, then keep passing `--context` | Plain `update-kubeconfig` | `--alias` keeps the `<profile>/<cluster>` naming; the command sets `current-context`, so the skill says to keep passing `--context` anyway (D6) | self |
| D14 | Logging | Module logger `logging.getLogger(__name__)` like the agent modules; every skip is WARNING, success and "no clusters" are INFO | INFO for skips | The agent configures no root handler, so only WARNING+ reaches container stderr through Python's last-resort handler; skips must be visible | self |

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
  - AC: tests for each case leave the existing file byte-identical and record a WARNING (`caplog`).
- MUST skip a profile whose calls fail (non-zero exit, timeout, bad JSON) and a cluster without an
  `https://` endpoint or CA data, still writing the clusters that worked; write no file when none
  worked.
  - AC: tests with one failing profile and one incomplete cluster (WARNING records name each); test
    with all failing writes no file.
- MUST retry a `list-clusters` that exited non-zero or timed out, once, after a delay (5 s;
  injectable in tests).
  - AC: a fake that fails the first call and succeeds the second yields the cluster; a missing
    `aws` binary is not retried.
- MUST NOT start discovery when there are no profiles, and MUST NOT read credentials or
  environment directly (`tests/test_plugin_layout.py`).
  - AC: `startup.run()` with no profiles starts no thread; layout test passes.
- MUST install kubectl in the agent image, pinned to minor 1.35 and checksum-verified.
  - AC: the `Dockerfile` block's commands, run here with `TARGETARCH=arm64` and the install target
    replaced by a temp dir, print `/tmp/kubectl: OK` from `sha256sum -c` and the temp binary's
    `version --client` prints v1.35.x.
- MUST document the behaviour: the `aws-agent-access` skill (EKS usage, `--context`, the
  fallback, failures, and that a mounted `~/.kube` is skipped rather than blocking startup),
  `plugins/aws/README.md`, the `docs/plugins.md` startup-hooks paragraph, and `kubectl` in the
  `*Cloud/IaC*` line of `persona/prompts/environment.md` (alphabetical).
  - AC: `rg -n 'kubectl' persona/prompts/environment.md plugins/aws/skills/aws-agent-access/SKILL.md
    plugins/aws/README.md docs/plugins.md` matches in each file; `tests/test_skills.py`,
    `tests/test_plugin_layout.py`, `tests/test_environment.py` and `tests/test_prompt.py` pass.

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
  if it returned a path, reads `profiles` and `region` from `context().settings` (region falls
  back to `profiles.DEFAULT_REGION` when None, as `write_config` does) and calls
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
- `plugins/aws/profiles.py`: `_check_overwritable(target, *, header, label, remedy)` and
  `_atomic_write(target, text)` generalised; they still raise `AwsProfilesError`, and the
  `~/.aws` messages stay byte-identical (remedy `remove that mount or
  plugins.aws.settings.profiles`). `kubeconfig.write` calls it with label `~/.kube` and remedy
  `not writing the EKS kubeconfig`, catches `AwsProfilesError`, logs it as a WARNING and returns
  None. Example: `~/.kube is mounted from the host; not writing the EKS kubeconfig`.
- `plugins/aws/plugin.yaml`: `hooks.startup` → `archie_plugins.aws.startup:run`; summary mentions
  EKS.
- `plugins/aws/tests/test_aws_kubeconfig.py` (new). Follow `test_aws_profiles.py` fixtures
  (`home`, `use_settings`).
- `Dockerfile`: kubectl block after the AWS CLI block.

### Error handling

| Failure | Response |
|---|---|
| Non-zero exit or 30 s timeout on `list-clusters` | retry once after `retry_delay`; then log warning naming the profile and the first stderr line; skip profile |
| Same on `describe-cluster` | log warning naming profile/cluster; skip cluster |
| `aws` missing or invalid JSON | no retry; log warning; skip profile |
| Cluster without `https://` endpoint or CA data (e.g. CREATING) | log warning; skip cluster |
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

### [x] M1 — Generated kubeconfig from background discovery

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
  dev/eks-dev-main get ns` lists namespaces; and run the `Dockerfile` kubectl block's commands
  into a temp dir (see the kubectl AC).
- **Outcome:** Added `plugins/aws/kubeconfig.py`, `plugins/aws/startup.py` (new manifest hook),
  public `check_overwritable`/`atomic_write` in `profiles.py`, shared fixtures in
  `plugins/aws/tests/conftest.py`, 45 tests in `plugins/aws/tests/test_aws_kubeconfig.py`, and the
  kubectl `Dockerfile` block. Evidence: `scripts/dev test plugins/aws/tests tests/test_plugin_layout.py
  tests/test_skills.py tests/test_plugin_manifest.py` 268 passed; ruff check and format clean.
  Real run here (10 profiles, temp HOME): `start` returned with the thread alive, the file was
  written about 3 s later (dir 700, file 600) with 6 contexts; `kubectl --context dev/eks-dev-main
  get ns` listed namespaces, as did internal-services and jigsaw-dev; secrets were Forbidden.
  production, staging and jigsaw-production returned 401 "must be logged in": their access entries
  don't include the `agent-access` role (`list-access-entries` on production), which is cluster
  config, not this change. The Dockerfile block, run into a temp dir with `TARGETARCH=arm64`,
  printed `kubectl: OK` and `Client Version: v1.35.12`.

### [x] M2 — Skill and docs

- **Approach:** add an EKS section and failure rows to
  `plugins/aws/skills/aws-agent-access/SKILL.md` (and its description); update
  `plugins/aws/README.md`, `docs/plugins.md` startup-hooks paragraph,
  `persona/prompts/environment.md` `*Cloud/IaC*` line. The skill's fallback uses `--alias
  <profile>/<cluster>` and keeps `--context` (D13), and says a mounted `~/.kube` is skipped with
  a warning, unlike `~/.aws/config`. Avoid the `FORBIDDEN_READS` strings in plugin `.md` files.
- **Test seam:** the skill and prompt tests.
- **Deliverable:** agents know to use `kubectl --context <profile>/<cluster>` and the fallback.
- **Verify:** the documentation AC's `rg` matches in each file, and `scripts/dev test tests/test_skills.py tests/test_plugin_layout.py
  tests/test_prompt.py tests/test_prompt_structured.py tests/test_prompt_subagent.py
  tests/test_agents.py tests/test_environment.py tests/test_kiro_agent_files.py plugins/aws/tests`
  passes.
- **Outcome:** Skill gained an "EKS and kubectl" section, four kubectl failure rows and a wider
  description; README gained an "EKS kubeconfig" section; `docs/plugins.md` and the
  `environment.md` Cloud/IaC list (a `kubectl` note line: contexts have no default, pass
  `--context`) updated. Evidence: `rg -c kubectl` matches 1/11/5/1 in environment.md, SKILL.md,
  README.md, plugins.md; the M2 test command plus `tests/test_plugin_manifest.py`: 336 passed.
  The fallback was run here against the generated file: `aws eks update-kubeconfig --name
  eks-dev-main --profile dev --alias dev/eks-dev-main --user-alias dev/eks-dev-main` kept 6
  contexts, 6 users and 6 clusters (no duplicates), set current-context, and `get ns` worked.

## Deviations

- M1 (D5): user entries are named `<profile>/<cluster>`, not by ARN; cluster entries stay ARN-named
  and are listed once per ARN. Two profiles in one account would otherwise share one user entry
  with one `AWS_PROFILE`. The skill's fallback adds `--user-alias <profile>/<cluster>` so it
  replaces our entries (D13).
- M1: clusters whose CA data isn't valid base64 are skipped. kubectl refuses to load the whole file
  when one `certificate-authority-data` is invalid (seen in a test), so one bad cluster would hide
  all the others.

## Risks

- The Docker image build is not run here (no Docker); only the kubectl block's commands are
  verified in this container.
- If the agent's lifespan stays busy for more than about 10 s after the hook, the first
  `list-clusters` and its retry could both time out at the socket; those profiles are skipped and
  the skill's fallback applies.

## Review

- Plan review: one pass. Fixed: the ❌ (`docs/system-prompt.md` has no tool list; dropped it),
  observable docs AC, a Verify step that re-runs the kubectl block into a temp dir, `caplog` ACs,
  the fallback's `--alias`/`--context` (D13), retry limited to exit/timeout (D9), logging levels
  (D14, the agent has no root handler), the `~/.kube` refusal message and catch, the region
  fallback, DescribeCluster recorded as verified, and the skill noting the `~/.kube` skip
  difference. Rejected: none. No second pass (the only ❌ was a doc-target fix).
- Code review: one round, `general` and `risk` in parallel (risk ran: subprocess construction,
  files written in HOME, a changed plugin hook). general: three ℹ️, all fixed (stale README
  fixture sentence; added `test_startup_returns_while_aws_blocks`, which runs `startup.run()` with a
  gated fake `aws` on `PATH`; the manifest test now loads the YAML). risk: no findings and one ❓,
  whether an agent restart could keep a `~/.kube/config` rewritten by the fallback (no header) and
  then skip it. Answer: containers run with `--rm` (`orchestrator/.../lifecycle.py:188`), so a new
  session never sees an old file; an agent restart inside a live container would keep the
  fallback's merged file, which still has every context, so no change was made.
- Spec check: every MUST traces to `test_aws_kubeconfig.py` tests or the recorded real-run and
  Dockerfile-block evidence; the extra `conftest.py` move serves those tests, and the base64 check
  is logged under Deviations.
- Merge risk: Medium: the startup hook path changed for every session with AWS profiles, so a
  defect in `startup.run` would stop the agent; tests cover the hook and manifest, and discovery
  runs on a thread that logs and swallows its own failures.

## Outcome

Sessions with AWS profiles start a background thread that writes `~/.kube/config` with one
`<profile>/<cluster>` context per EKS cluster in the plugin region, and the image gains kubectl
1.35. Evidence: full suite `scripts/dev test` 7370 passed (before the review fixes); after them
the AWS/plugin rows passed 269 three times; ruff check and format clean. Real run here: 6 contexts
in about 3 s; kubectl worked on dev, internal-services and jigsaw-dev. Not verified: a Docker
image build (no Docker here); kubectl on production, staging and jigsaw-production, which return
401 because their access entries lack the `agent-access` role.

PR: https://github.com/simon-downes/archie-nexus/pull/119

## Follow-ups

- Optional `eks_regions` setting if clusters appear outside the plugin region.
- Infra (outside this repo): add EKS access entries for the `agent-access` role in production,
  staging and jigsaw-production, matching the other three clusters.
