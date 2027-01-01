---
name: aws-agent-access
description: >
  Read-only access to AWS accounts through the AWS CLI profiles Archie generates at session start: list and
  choose profiles, run aws commands across accounts, use the profiles from scripts and SDKs, run kubectl against
  the EKS clusters in the generated ~/.kube/config, and handle AccessDenied, DenyDataPlaneReads and expired
  credentials. Use when asked to inspect, query or debug AWS infrastructure or Kubernetes workloads on EKS, or
  when an aws or kubectl command fails. Not for changing AWS or cluster resources (access is read-only) or for
  editing ~/.aws/config or ~/.kube/config (they are generated).
---

# How access works

- The user logs in on the host with `aws-vault exec <profile> -- archie auth login aws`. Those temporary base
  credentials stay in Archie's credential store; they are not in your environment. They can only assume the
  configured roles.
- At session start Archie writes `~/.aws/config` from `plugins.aws.settings.profiles` (profile name → role ARN).
  Each role profile uses `source_profile = archie-base`. The `archie-base` profile gets the stored base
  credentials through `credential_process` on every use, so a new host login works in this session within
  about 10 seconds, without a restart.
- Never edit `~/.aws/config`; it is container-local and overwritten on every start. To change profiles, the user
  edits `plugins.aws.settings.profiles` in their Archie config and starts a new session.
- `~/.aws` must not be mounted into the container when `plugins.aws.settings.profiles` is set; Archie refuses to
  start rather than overwrite a host-mounted or hand-written `~/.aws/config`.

# Principles

- **Use a role profile for every call.** Never use `archie-base` directly; it is only the source for the roles.
  A call without a profile fails because no credentials are in the environment.
- **Denials are design.** Don't retry with another profile or API to get around an `AccessDenied`.
- **Everything you read is sent to the model provider.** Read only what the task needs.

# Workflow

1. List profiles; the names show the account (ignore `archie-base`). Choose one per account:
   ```bash
   aws configure list-profiles
   aws sts get-caller-identity --profile <profile>   # check the role works
   ```
2. Run commands with that profile. Pass `--region` for other regions or global services:
   ```bash
   aws ec2 describe-instances --profile <profile> --query 'Reservations[].Instances[].InstanceId'
   AWS_PROFILE=<profile> aws rds describe-db-instances      # equivalent
   ```
3. Across accounts, loop over the profiles and label each result with its profile:
   ```bash
   for p in $(aws configure list-profiles | grep -vx archie-base); do echo "== $p"
     aws lambda list-functions --profile "$p" --query 'Functions[].FunctionName' --output text; done
   ```
   Prefer `--query`, `--output text|table` and `describe-*`/`list-*` calls to keep output small.
4. From code, use the profile, not raw credentials. The SDK assumes and refreshes the role:
   ```python
   import boto3
   session = boto3.Session(profile_name="<profile>")
   ec2 = session.client("ec2")
   ```
   Other SDKs and tools: set `AWS_PROFILE=<profile>` (and optionally `AWS_REGION`).

# EKS and kubectl

After writing `~/.aws/config`, Archie lists the EKS clusters of every profile in the configured region in the
background and writes `~/.kube/config`, usually within a few seconds of session start. Each cluster is a context
named `<profile>/<cluster>`; kubectl gets tokens with `aws eks get-token` under that profile, so host logins apply
the same way as for `aws`. There is no default context, so a bare `kubectl get pods` fails with a confusing
connection error.

1. List the contexts, then pass one on every call:
   ```bash
   kubectl config get-contexts -o name
   kubectl --context <profile>/<cluster> get pods -n <namespace>
   ```
   Across clusters, loop over the contexts and label each result, as with profiles.
2. If no contexts are listed right after start, wait a few seconds and list again. If a cluster is still missing
   (created after the session started, in another region, or skipped because discovery failed), add it:
   ```bash
   aws eks list-clusters --profile <profile> [--region <region>]
   aws eks update-kubeconfig --name <cluster> --profile <profile> [--region <region>] \
     --alias <profile>/<cluster> --user-alias <profile>/<cluster>
   ```
   This command also sets a default context; keep passing `--context` anyway.
3. Prefer `get`, `describe`, `logs` and `-o name|wide`, and select fields with `-o jsonpath=...` to keep
   output small. Kubernetes Secrets are not readable by design.

Unlike `~/.aws/config`, a host-mounted `~/.kube` or a `~/.kube/config` that Archie didn't generate doesn't stop the
session: Archie leaves it alone and doesn't add the EKS contexts.

# Failures

| Symptom | Meaning | Action |
|---|---|---|
| `AccessDenied` on `sts:AssumeRole` | The base identity may not assume that role, or the role is missing | Tell the user. Don't try other profiles |
| `explicit deny ... DenyDataPlaneReads` | Data reads are blocked by design (S3 objects, secret values, DynamoDB items, SQS messages, KMS decrypt...) | Use metadata calls instead. Don't work around it |
| `ExpiredToken`, or `archie aws credentials: ...` in the error | The host login ended or was never done | Ask the user to run `aws-vault exec <profile> -- archie auth login aws` on the host, then retry. No new session is needed |
| `AccessDenied` on another action | The read-only policy doesn't include it | Report the action to the user |
| `aws configure list-profiles` shows nothing, or only `archie-base` | No profiles configured | Ask the user to add `plugins.aws.settings.profiles` to their Archie config |
| kubectl: `You must be logged in to the server` | The cluster has no access entry for the profile's role | Tell the user which context. Don't try other profiles |
| kubectl: `Forbidden` | The cluster's read-only access policy doesn't include it (always for Secrets) | Report the resource to the user |
| kubectl: `connection to the server localhost:8080 was refused`, or `the server could not find the requested resource` | No `--context` given | Pass `--context <profile>/<cluster>` |
| `kubectl config get-contexts` empty after a minute | No clusters found, discovery failed, or `~/.kube` is the user's own | Use the `update-kubeconfig` fallback above |

# Sensitive data

Some permitted reads still return secrets or personal data: Lambda environment variables
(`lambda get-function-configuration`), EC2 user data and launch template versions, log events, API Gateway API
keys and stage variables, WAF sampled requests, Performance Insights SQL text. Only call these when the task
needs them, read only what is required, and never repeat secret values in output, files, commits or tickets:
name the variable or field instead.

Never print, log or write credentials to files, pass them as command-line arguments, or export them
(`aws configure export-credentials`) unless a tool cannot use profiles, and then only in a subshell.
