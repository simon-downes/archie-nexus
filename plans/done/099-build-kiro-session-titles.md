# 099 — Session titles on Kiro's light tier

Status: done
Branch: build-it/099-kiro-session-titles (base: main @ 636dc80)
Worktree: /workspace/.git/build-it-worktrees/099-kiro-session-titles

## Objective

Session titles (plan 083) are written by a catalogue model the orchestrator calls directly,
by default `bedrock-openai-gpt-5-6-luna`. Users who run on a Kiro subscription want titles
billed to Kiro credits instead of Bedrock. `orchestrator.title_model: kiro` will title
sessions with Kiro on the model of the `light` subagent tier (`agent.subagents.kiro.light`,
plan 095), by running `kiro-cli` headless in a one-shot `archie:latest` container.
Catalogue keys keep working unchanged, and the default stays Bedrock.

## Context

- The user asked to "use kiro using the light model agent" for titles. "Light" is the 095
  subagent tier. On Kiro it is the worker agent `archie-worker-light`, pinned to
  `agent.subagents.kiro.light` (default `gpt-5.6-luna`). That agent can't be reused here: it
  is written inside a session container, points at that container's in-process MCP server,
  and carries the worker prompt and tools. Titles reuse the tier's **model**, through their
  own tool-less agent.
- The 095 tier work had been merged into the 093 branch by mistake. It reached main with
  PR #40 (636dc80), and this plan is based on that commit.
- `kiro-cli` exists only in the session image (`Dockerfile`: `~/.local/bin`, user `archie`,
  `CMD` only, so a command argument replaces it), not on the host where the orchestrator
  runs. The user chose a one-shot container per title. A host install was rejected: its
  version can drift from the image, and a host `kiro-cli login` would take precedence over
  `KIRO_API_KEY`. `docker exec` into the session was rejected because ended sessions are
  titled on view and have no container.
- Interview: Q1 the light agent "should already exist" (it was on the 093 branch); Q2 resolve PR #40's conflicts so it could merge first; Q3 one-shot container; Q4 `title_model: kiro` on the light tier.
- The user chose `title_model: kiro` as the only Kiro form (no `kiro/<id>` override):
  changing the light tier moves titles with it.
- Kiro headless mode (https://kiro.dev/docs/cli/headless/): `kiro-cli chat --v3
  --no-interactive`, the instruction on stdin, `KIRO_API_KEY` auth, `--agent <name>`,
  `--output-format stream-json` ("the run's ACP events as JSON Lines on stdout", ending in
  `{"type":"runError","data":{…,"message"}}` on failure). The exact line shape is **not
  documented**, so M1 captures it before any parser is written.
- Known flaky test, unrelated: `tests/test_kiro_harness.py::test_question_call_failed_by_kiro_clears_it`
  hangs on main in session containers. Deselect it when running the full suite.

## Baseline

- Check commands: `env -u ARCHIE_BACKEND -u ARCHIE_SESSION_ID scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check <files>`
- Setup: `scripts/dev sync`
- Setup leftovers: `.venv-archie`
- Failing before this work: `tests/test_kiro_harness.py::test_question_call_failed_by_kiro_clears_it` hangs (also on clean main in session containers); deselected in every run
- Not included: none

## Decisions

| # | Decision | Chosen | Rejected | Why | Source |
|---|---|---|---|---|---|
| D1 | Where `kiro-cli` runs | `docker run --rm -i --pull never archie:latest sh -c …` per title call | host `kiro-cli`; `docker exec` into the session | user choice; same pinned build as sessions, nothing to install on the host, works for ended sessions | user Q3 |
| D2 | Config | `orchestrator.title_model: kiro` (exact string) selects Kiro; the model is `agent.subagents.kiro.light` read on every call | `kiro/<id>`; a new `orchestrator.title_backend` key | user choice; one knob, and the schema type (`str \| None`) doesn't change | user Q4 |
| D3 | Kiro agent | Generated per call inside the container: `~/.kiro/agents/archie-title.json` = `{"name": "archie-title", "description": "Archie session titles", "prompt": SYSTEM_PROMPT, "model": <light id>, "tools": [], "resources": [], "includeMcpJson": false, "includePowers": false}` | Kiro's default agent with `--model` | the default agent brings built-in tools and a large prompt: more credits, and tool calls on untrusted text | self |
| D4 | Getting the agent into the container | The agent JSON goes in env var `ARCHIE_TITLE_AGENT` (passed `-e NAME`, value from the docker CLI's env), and the `sh -c` script writes it out; no bind mounts | mounting a host temp dir as `~/.kiro` | the host user's uid needn't match the container's 1000, and there are no temp dirs to clean up; the prompt holds no conversation content | self |
| D5 | Conversation input | `render_input(...)` on the container's stdin (`docker run -i`) | positional argument | keeps conversation text out of argv and `ps` | self |
| D6 | Credential | `archie_shared.credentials.get_credential("kiro")` `.api_key`; `KeyError`/`ValueError` from it is logged at WARNING and treated as no credential; then host `KIRO_API_KEY`. Passed as `-e KIRO_API_KEY` with the value only in the docker CLI's env | stored credential only, no env fallback | same order and error handling as the agent's `resolve_api_key` (`agent/.../kiro/harness.py`), so one key setup serves sessions and titles | self |
| D7 | Kiro settings in the container | The script writes `~/.kiro/settings/cli.json` = `{"telemetry.enabled": false, "chat.enableKnowledge": false, "chat.enableCodeIntelligence": false}` | telemetry only, as `agent_files.merge_settings` does | headless V3 turns knowledge and code intelligence on by default, which sessions don't hit (ACP); the image's `~/.kiro` has no settings to keep | self |
| D8 | Flags | `kiro-cli chat --v3 --no-interactive --agent archie-title --trust-tools= --output-format stream-json`, wrapped in `exec timeout 20` | `--trust-all-tools` | trust nothing; the agent has no tools anyway | self |
| D9 | Container name | `archie_title_<12 hex>` (`secrets.token_hex(6)`) | `archie-title-…` | `list_sessions` filters `name=archie-` and `parse_container_name` would read `archie-title-<sid>` as a session | self |
| D10 | Timeouts | Kiro's limit is the in-container `timeout 20` (exit 124). The host-side subprocess timeout `HOST_TIMEOUT = 30.0` is a backstop for a stuck docker CLI or container start; on expiry it runs `docker rm -f <name>` (10 s timeout, errors ignored), so a call blocks a worker thread for at most 40 s. Both give the error `Kiro title call timed out after 20 s` | one shared clock; 60 s/75 s (the first choice, cut after timing); the existing 15 s `REQUEST_TIMEOUT` | the inner timer starts only once the container is up, so the outer one must be longer or the two race; container start plus Kiro start takes several seconds (measured: 6.2-7.3 s per call on `gpt-5.6-luna`, 8.9-10.6 s on `claude-haiku-5.5`, outside docker) | self |
| D11 | Missing image | `--pull never` on `docker run`; exit 125 with `No such image` in stderr → error `Image 'archie:latest' not found locally: run \`archie build\`` | `docker.check_image` before each call | without `--pull never`, `docker run` would try Docker Hub; `check_image` has no timeout and reports a stopped daemon as a missing image, and this way one bounded subprocess covers both | self |
| D12 | Cost | `credits` = sum of `promptTurnSummaries[].usage` with `unit == "credit"` (as `translate.py` `credits()`), from every completion record in the stream, including failed runs. `Titler.generate` prices them: `cost = credit_cost(credits, 0.0, config.kiro.credits)` | pricing against the period's running total | the cost appears only in a log line. Title credits aren't in session logs, so session ledgers don't count them (documented) | self |
| D13 | Log line and model key | `TitleResult.model_key` = `kiro/<light id>` for every Kiro call, success or failure; a config that can't be read stays `None` (logged `-`), as today. `TitleResult.credits: float \| None`: None for catalogue models, the parsed credits (0.0 when none were reported) for every Kiro call. `_log_call` adds ` credits=%.4f` before `result=` when `credits is not None` | a separate Kiro log line | one line per call, and it stays greppable | self |
| D14 | Secret hygiene | Every string from the container (stderr, `runError.message`) has the key replaced by `[redacted]` before it reaches `TitleResult.error` or a log, as the harness's `AcpClient(redact=[key])` does | trusting Kiro not to echo it | R3 is a MUST, and Kiro output isn't ours to guarantee | self |
| D15 | Concurrency | Unchanged: `TITLE_CONCURRENCY = 2` gives at most 2 title containers at once | a separate Kiro limit | the tracker already bounds calls, and a title container lives under a minute | self |
| D16 | Code location | New `orchestrator/src/archie_orchestrator/kiro_titles.py`; `titles.Titler.generate` branches on `model_key == KIRO_TITLE_MODEL` | inline in `titles.py` | `titles.py` is 515 lines of provider code; the Kiro path has its own command, parser, subprocess and errors | self |

## Requirements

- R1 MUST title sessions through Kiro when `orchestrator.title_model` is `kiro`, using the
  Kiro model id in `agent.subagents.kiro.light` at the time of the call.
  - AC: with `title_model: kiro` and `agent.subagents.kiro.light: claude-haiku-5.5`, the
    agent JSON passed in `ARCHIE_TITLE_AGENT` has `"model": "claude-haiku-5.5"`, and the log
    line says `model=kiro/claude-haiku-5.5`.
- R2 MUST run `kiro-cli` in a one-shot `archie:latest` container that is removed when it
  exits, with no mounts.
  - AC: the `docker run` argv contains `--rm`, `-i`, `--pull never`, a name matching
    `^archie_title_[0-9a-f]{12}$`, no `-v`/`--mount`, and `archie:latest`.
- R3 MUST NOT put the Kiro API key or conversation text in argv, log lines or error text.
  - AC: a test with a stderr and `runError.message` that echo the key asserts that neither the
    key nor the `FIRST REQUEST` text appears in the argv, the captured log or
    `TitleResult.error`.
- R4 MUST give Kiro a tool-less agent whose prompt is the existing `SYSTEM_PROMPT`, and MUST
  send `render_input(title_input)` on stdin.
  - AC: the `ARCHIE_TITLE_AGENT` JSON equals the D3 object, and the faked run's `stdin`
    equals `render_input(title_input)`.
- R5 MUST reuse the existing reply handling: `KEEP`, `clean_title` and rejection behave as
  for catalogue models.
  - AC: new tests in `tests/test_kiro_titles.py`, with fixture-shaped streams carrying these
    replies: a quoted title gives the cleaned title; `KEEP` with a current title gives
    `keep=True`; `KEEP` without one, and `I'm sorry…`, give `error="rejected reply"`.
- R6 MUST fail the call (keeping the current name, with the tracker's existing cool-down) on
  each case below, with a `TitleResult.error` of at most 300 characters and one WARNING log
  line. Each message is raised as `KiroTitleError`, so `_error_text` gives
  `KiroTitleError: <message>`; tests assert the message as a substring:
  - no key: `No Kiro API key: run \`archie auth login kiro\``, and docker never runs;
  - image missing: `Image 'archie:latest' not found locally: run \`archie build\``;
  - docker CLI can't be executed (`OSError`): `Cannot run docker: <exc>`;
  - docker's own failure (exit 125, 126 or 127 with no stream output, other than the missing
    image): `docker run failed (exit <code>): <last stderr line>`. `timeout` inside the
    container also uses 126/127 when it can't run `kiro-cli` (an outdated image); that case
    gets this label too, and the stderr line names the cause. Accepted;
  - the stream contains `runError`: its `data.message`;
  - exit 124, or the host backstop expires: `Kiro title call timed out after 20 s` (the
    backstop also runs `docker rm -f archie_title_…`);
  - any other non-zero exit: `kiro-cli exited <code>: <last stderr line>`.
  - AC: one test per case through `Titler.generate` with `_run_docker` faked (the image
    case returns exit 125 and `docker: Error response from daemon: No such image:
    archie:latest`; the `OSError` case raises `FileNotFoundError` from the fake).
- R7 MUST log the call's credits, including for failed calls, and price them at
  `kiro.credits` rates.
  - AC: a stream with credit usage 0.0123 under `rate_usd: 0.02` logs `credits=0.0123` and
    `cost_usd=0.000246`; a `runError` stream that still carries a completion with usage logs
    its credits on the WARNING line. That stream may be synthetic: the `title_ok.jsonl` records
    followed by a `runError` line, if M1's failing run reports no usage.
- R8 MUST NOT change behaviour for catalogue `title_model` values or `null`.
  - AC: the existing `tests/test_session_titles.py` and `tests/test_session_title_tracking.py`
    pass unchanged, and catalogue log lines carry no `credits=` field.
- R9 MUST keep tests from spawning docker: the conftest autouse guard blocks the Kiro
  subprocess unless a test is marked `title_calls`.
  - AC: an unmarked test that calls `Titler(...).generate` with `title_model: kiro` and a key
    set gets an error containing `title model calls are disabled in tests`.
- R10 SHOULD document `title_model: kiro` in `docs/config.md`, `docs/architecture.md`
  (Session titles) and `docs/kiro.md`, including that title credits aren't counted in
  sessions' period totals.

## Design

### Flow

```
Titler.generate(session_id, title_input)
  config = self._config()
  config.orchestrator.title_model == "kiro"?
    light = config.agent.subagents.kiro.light;  model_key = "kiro/" + light
    kiro_titles.complete(light, SYSTEM_PROMPT, render_input(title_input))
      key = _api_key()                                   (else KiroTitleError, credits 0)
      name = archie_title_<hex12>; argv = docker_command(name)
      _run_docker(argv, env={**os.environ, KIRO_API_KEY, ARCHIE_TITLE_AGENT},
                  stdin=user, timeout=HOST_TIMEOUT)      (module-global lookup: the test seam; OSError → KiroTitleError)
      parse_stream(stdout) -> text, credits, run_error
      exit/run_error -> KiroTitleError(message redacted, credits)
      -> KiroCompletion(text, credits)
    cost = credit_cost(credits, 0.0, config.kiro.credits)
  else: existing catalogue path (credits None)
  KEEP / clean_title / reject  (shared)
  _log_call(...)
```

`SCRIPT` (a module constant; no interpolated values):

```sh
set -e
mkdir -p "$HOME/.kiro/agents" "$HOME/.kiro/settings"
printf '%s' "$ARCHIE_TITLE_AGENT" > "$HOME/.kiro/agents/archie-title.json"
printf '%s\n' '{"telemetry.enabled": false, "chat.enableKnowledge": false, "chat.enableCodeIntelligence": false}' > "$HOME/.kiro/settings/cli.json"
exec timeout 20 kiro-cli chat --v3 --no-interactive --agent archie-title --trust-tools= --output-format stream-json
```

`docker_command(name)` = `["docker", "run", "--rm", "-i", "--pull", "never", "--name", name,
"-e", "KIRO_API_KEY", "-e", "ARCHIE_TITLE_AGENT", IMAGE_TAG, "sh", "-c", SCRIPT]`.

### Code structure

- `orchestrator/src/archie_orchestrator/kiro_titles.py` (new):
  - Constants: `KIRO_TITLE_MODEL = "kiro"`, `TITLE_AGENT = "archie-title"`,
    `KIRO_TIMEOUT = 20`, `HOST_TIMEOUT = 30.0` and `SCRIPT`.
  - Types: `KiroCompletion(text: str, credits: float)` and
    `KiroTitleError(RuntimeError)` with a `.credits: float` attribute.
  - Builders: `title_agent_config(model_id, system) -> dict` and
    `docker_command(name) -> list[str]`.
  - Parsing: `parse_stream(stdout: str) -> StreamResult(text, credits, run_error: str | None)`.
  - `_api_key() -> str | None`.
  - `_run_docker(argv, env, stdin, timeout) -> subprocess.CompletedProcess[str]`. This is
    the only function that spawns the title container, and it is the test seam.
  - `_remove(name)` for `docker rm -f`.
  - `complete(model_id, system, user) -> KiroCompletion`.
- `orchestrator/src/archie_orchestrator/titles.py`: `TitleResult.credits: float | None =
  None`; the `Titler.generate` branch, which reads the credits on `KiroTitleError` too and
  prices them; `_log_call` adds ` credits=`; the module docstring mentions the Kiro path.
- `shared/src/archie_shared/schemas.py`: `OrchestratorConfig` docstring only (`title_model`
  may be `kiro`). No schema change.
- `tests/conftest.py`: the autouse guard also patches `archie_orchestrator.kiro_titles._run_docker`
  with the same `_blocked`.
- `pyproject.toml`: the `title_calls` marker text covers the Kiro subprocess.
- `tests/test_kiro_titles.py` (new), fixtures `tests/fixtures/kiro/title_ok.jsonl` and
  `title_run_error.jsonl` (+ `.stderr.txt` siblings when M1 finds stderr content worth
  keeping).

## Milestones

### [x] M1 — Capture Kiro's headless title output (prefactor)

- **Approach:** run inside an Archie Kiro session container. It has `kiro-cli` (the same
  build as `archie:latest`), and any process in it can read the stored key from the agent's local socket with
  `archie_agent.local_api.get_credential("kiro").api_key` (`ARCHIE_AGENT_SOCKET`; plan 090).
  `host_config.get_credential` doesn't work in a subprocess: it needs the agent token, which
  the agent removes from its environment. Run
  `/opt/archie/venv/bin/python` with a small script that does three things. It reads the key
  into a variable, never printing it. It writes the D3 agent and the D7 settings into a
  throwaway `HOME` (`tempfile.mkdtemp()`). It runs `kiro-cli` via `subprocess.run` with
  `env={**os.environ, "HOME": tmp, "KIRO_API_KEY": key}`, the D8 flags, and a short
  `render_input` sample on stdin. Stdout and stderr go to separate files.
  Before it exits, the script checks each output file for the key and prints
  `key absent: True|False` per file.
  ⚠️ This uses the user's Kiro key and costs a fraction of a credit per run. Get the user's
  go-ahead first. Before committing, redact `sessionId`s and any account identifiers.
- **Tasks:**
  1. A successful run → stdout as `tests/fixtures/kiro/title_ok.jsonl`.
  2. A failing run (agent `model: "no-such-model"`) → `title_run_error.jsonl`.
  3. In a short "Stream shape" note under Deviations, record:
     - the list of `type` values;
     - the path to reply text, and whether chunks are deltas or cumulative;
     - whether subagent or non-root text can appear and how it's marked;
     - the path to credits;
     - the terminal record on success and on failure;
     - which stream carries the JSON Lines, and what stderr holds on success and on failure;
     - each run's exit code;
     - whether Kiro accepts `tools: []` and the D7 keys (look for warnings on stderr), and
       whether `name` is required.
     If anything contradicts D3–D8, record the change there too.
- **Deliverable:** two committed fixtures and the "Stream shape" note.
- **Verify:** `jq -r '.type' tests/fixtures/kiro/title_ok.jsonl | sort | uniq -c` lists the
  record types; the capture script printed `key absent: True` for every file; and
  `rg -n 'sess_|sessionId": "[0-9a-f-]{36}' tests/fixtures/kiro/title_*` shows only
  redacted IDs.

- **Outcome:** captured with kiro-cli 3.1.0 (`/tmp/099-capture.py`, not committed), two runs
  using about 0.027 credits each. `tests/fixtures/kiro/title_ok.jsonl` has 24 records
  (runStarted, 22 sessionUpdate, runFinished), reply "Kiro session title generation", exit
  0. `title_run_error.jsonl` has 12 records ending in runError, exit 1. The script printed
  `key absent: True` for every stdout and stderr file. `sess_<uuid>` is replaced by
  `sess_fixture`. See "Stream shape" under Deviations.

### [x] M2 — `title_model: kiro` titles sessions through a one-shot container

- **Approach:**
  - Build `kiro_titles.py` per Design.
  - Credential lookup per D6. Pass secrets by `-e NAME` with the values in the subprocess
    env, as `lifecycle._run` does with `docker.run_container`.
  - `_run_docker` uses `subprocess.run(argv, input=stdin, capture_output=True, text=True,
    timeout=timeout, env=env, check=False)`.
  - Write `parse_stream` against the M1 fixtures and the M1 note. Skip lines that aren't JSON
    objects. Take reply text from root chunks only, joined in order (or the last one, if M1
    finds chunks are cumulative).
  - `complete` must call `_run_docker` as a module global, not a bound default, so the
    conftest patch takes effect.
  - Map outcomes in this order: `runError` → exit 124 → exit 125 with `No such image` →
    exit 125/126/127 with empty stdout → other non-zero → success.
  - **Test seam:** `Titler(lambda: config).generate(...)` with `kiro_titles._run_docker`
    monkeypatched to record its arguments and return a `CompletedProcess` built from a
    fixture. Mark the tests `title_calls`,
    and set the key with `KIRO_API_KEY` via `monkeypatch.setenv` (no store), since the
    autouse `ARCHIE_HOME_DIR` fixture gives an empty store.
- **Wiring:**
  - `Titler.generate` → `kiro_titles.complete(light, SYSTEM_PROMPT, user)` →
    `kiro_titles._run_docker`, looked up at call time.
  - `KiroTitleError.credits` flows back into `TitleResult.credits` and its cost.
  - `tests/conftest.py::_no_title_model_calls` replaces `_run_docker` for unmarked tests.
    Marked tests replace it per test.
  - No new state. The tracker is unchanged.
- **Edge cases:**
  - Malformed stored `kiro` credential (`KeyError`/`ValueError`) → WARNING, then the env
    fallback (D6).
  - Stream holds both text and `runError` → the call fails with the `runError` message; any
    reported credits are kept.
  - Exit 0 with empty text → `rejected reply` (the existing rule).
  - The backstop timeout fires (`TimeoutExpired`) → `_remove(name)`, then the D10 error,
    with credits 0.0.
  - Multi-line stderr → use only its last non-blank line, redacted (D14), then clipped by
    `_error_text`.
  - `agent.subagents.kiro.light` changes between calls → each call reads the current
    config (D2).
- **Tasks:**
  1. `kiro_titles.py` with the functions in Design.
  2. `titles.py`: `TitleResult.credits`, the `generate` branch, the `_log_call` credits field,
     and docstrings.
  3. `tests/conftest.py` guard and the `pyproject.toml` marker text.
  4. `tests/test_kiro_titles.py` covering R1–R9 and the edge cases, in R order.
  5. Docs:
     - `docs/config.md`: `title_model` accepts `kiro`; it uses the light tier and needs the
       image and a Kiro key.
     - `docs/architecture.md`, Session titles paragraph: the one-shot container, credits in
       the log line, and that they aren't in period totals.
     - `docs/kiro.md`: a short "Session titles" section.
     - The `OrchestratorConfig` docstring.
- **Deliverable:** with `title_model: kiro`, `Titler.generate` returns a cleaned title from a
  faked Kiro container run, and logs `model=kiro/<light> … credits=… result=ok`. Catalogue
  models are unchanged.
- **Verify:**
  - Focused tests: `env -u ARCHIE_BACKEND -u ARCHIE_SESSION_ID scripts/dev test tests/test_kiro_titles.py tests/test_session_titles.py tests/test_session_title_tracking.py`.
  - The full suite with
    `--deselect tests/test_kiro_harness.py::test_question_call_failed_by_kiro_clears_it`.
  - `scripts/dev ruff check .` and `scripts/dev ruff format --check <touched files>`.

- **Outcome:** built `kiro_titles.py` (`complete`, `parse_stream`, `docker_command`,
  `title_agent_config`, `_api_key`, `_run_docker`, `_remove`, `SCRIPT`) and the
  `Titler.generate` branch. `generate` now dispatches to `_catalogue` and `_kiro`, and a
  private `_KiroCallError` carries a failed call's model key and credits. Also updated:
  `_log_call` (` credits=`), `TitleResult.credits`, the conftest guard, the `pyproject.toml`
  marker, and the docs (`config.md`, `architecture.md`, `kiro.md`, the `OrchestratorConfig`
  docstring). Evidence:
  - `tests/test_kiro_titles.py`, `tests/test_session_titles.py` and
    `tests/test_session_title_tracking.py` give 107 passed.
  - The full suite gives 5899 passed and 1 deselected (baseline 5868).
  - `ruff check .` is clean, and `ruff format --check` is clean on the touched files.
  - Real-run check: `/tmp/099-script-check.py` ran `kiro_titles.complete` with
    `_run_docker` swapped for running `sh -c SCRIPT` locally, and `_api_key` stubbed
    because this container blocks host-store reads. It used real kiro-cli and the stored
    key, and returned `'Fix flaky question test'` for 0.0292 credits. It wrote the agent
    file and the D7 settings.

### [ ] M3 — Host smoke test (user-run)

- **Approach:** the session container has no docker, so the real end-to-end run happens on
  the host. Give the user exact steps.
- **Tasks:**
  1. On the host, set `orchestrator.title_model: kiro`.
  2. Make sure `archie auth login kiro` is done and `archie build` is current.
  3. Restart `archie serve`, then start a session with a first prompt.
  4. Check the orchestrator log and the sidebar.
- **Deliverable:** a real session gets a Kiro-written title.
- **Verify:**
  - `rg 'Session title .* model=kiro/' ~/.nexus/logs/` shows `result=ok` with non-zero
    `credits`.
  - `docker ps -a --filter name=archie_title_` is empty a minute later.

- **Outcome:** not run, because the build ran in a session container with no docker. The
  steps are in the PR body for the user. Not verified: the real `docker run` wrapper (the
  argv, `-e NAME` passing, `--pull never`, `sh -c`, and the image user's `$HOME`).

## Risks

- Kiro's stream-json shape may change between Kiro releases. `parse_stream` is pinned to
  fixtures from one version, and `archie build` can pull a newer Kiro. A shape change shows
  up as `rejected reply` or a `kiro-cli exited` error on the WARNING line, not as a crash.
- Each title takes several seconds and a container's memory. This is bounded by
  `TITLE_CONCURRENCY = 2`.
- If the orchestrator shuts down during a call, the worker thread waits for `subprocess.run`
  (at most 40 s; 083 accepted the same for its SDK calls). The container ends itself through
  `timeout 20`.

## Deviations

- M1, stream shape (kiro-cli 3.1.0). Every stdout line is a JSON object
  `{"type", "data"}`. Types seen: `runStarted`, `sandboxStatus`, `sessionUpdate`,
  `runFinished`, `runError`.
  - `sessionUpdate.data` = `{sessionId, update}`, where `update` is an ACP `session/update`
    payload.
  - Reply text arrives as `update.sessionUpdate == "agent_message_chunk"` with
    `content.text` as **deltas**: "K", "iro", " session", and so on.
  - Success ends with `runFinished.data = {sessionId, status: "success", stopReason,
    finalText, finalTextTruncated}`. `finalText` holds the whole reply.
  - Credits come in `update.sessionUpdate == "session_info_update"` with
    `_meta.kiro.kind == "turn_completion"`, under `_meta.kiro.promptTurnSummaries[]`, the same
    as in ACP sessions. A later `session_usage` record repeats them, and is not added.
  - Failure (agent model not offered) ends with `runError.data = {sessionId, stage:
    "prompt", message}`. It has no turn_completion, exit code 1, and empty stderr.
  - Stderr on success is one `[INFO] [KRS] …` line. No warnings came for `tools: []`, the
    D7 settings keys or `name`.
  - No subagent text appears (the agent has no tools).
  - Effect on M2: `parse_stream` takes `runFinished.data.finalText` when it's a string,
    else the root chunks joined in order. Credits are summed over `turn_completion`
    records only.
- M1: Kiro still counts about 5k tokens of built-in tool definitions in the title agent's
  context, despite `tools: []`. `excludedTools: ["*"]` made no difference (tried; not
  adopted). The cost is about 0.027 credits per title on `gpt-5.6-luna`. No change to
  scope.

- After the PR: the timeouts were cut from 60 s (in the container) and 75 s (host) to 20 s and
  30 s. Six real runs on `gpt-5.6-luna` took 6.2–7.3 s (median 6.4 s): `kiro-cli` started
  at 2.0 s, the turn started at 4.5 s, and Kiro's `elapsedTime` was 1.4 s. Three runs on
  `claude-haiku-5.5` took 8.9–10.6 s. These were measured outside docker, so container
  start is not included. A stuck call now holds a title slot for at most 40 s, not 85 s.

## Review

- Plan review: 2 passes (review-plan criteria, clean-context reviewer). Pass 1 found 17 issues; all fixed in the plan (timeouts, image check, docker-vs-Kiro errors, redaction, credential handling, agent name, marker text, failure credits, M1 key source and recording, Wiring, `complete` signature, failure `model_key`). Pass 2 found M1's key source wrong (fixed: `archie_agent.local_api`), an unbounded `check_image` (fixed: dropped for `--pull never` and stderr mapping), error-prefix ambiguity (fixed: substring ACs on `KiroTitleError: ...`), 126/127 labelling (accepted, noted in R6), the config-failure `model_key` (fixed: `None`), and the R7 failure-credit fixture (fixed: synthetic stream allowed).

- Code review: 1 round with the `general` and `risk` roles (`risk` because of secrets,
  shell construction and a config value).
  - `general` raised 5 ℹ️ and 1 ❓, all fixed:
    - the misplaced D9 comment is now a docstring under `CONTAINER_PREFIX`;
    - the module docstring now includes `--pull never`;
    - new test for a 126/127 exit after streamed output (it stays `kiro-cli exited` and
      keeps its credits);
    - new test for `_remove` against `subprocess.run` (argv, 10 s, errors ignored);
    - empty stderr now reads `(no stderr)` instead of a bare `: `;
    - ❓ the host-backstop timeout now keeps credits parsed from `TimeoutExpired.stdout`, with
      a test.
  - `risk` had no findings and 1 ❓: can the title agent run Kiro's built-in tools or the
    bundled `general-task-execution` subagent on untrusted input? Probed with
    `/tmp/099-tool-probe.py`: real kiro-cli, the real `SCRIPT` and agent, and three
    injection prompts asking for a shell `touch`, a file read, and a subagent run. None
    produced a `tool_call` event, neither marker file was created, the replies were ordinary
    titles, and the key appeared in no output.
    - Defence in depth: `complete` now redacts the key from the reply text too, with a test.
- Spec check: every MUST R1–R9 traces to a test in `tests/test_kiro_titles.py`, and R8 also to
  the unchanged `tests/test_session_titles.py` and `tests/test_session_title_tracking.py`.
  R10 traces to the doc edits.
- Checks after the fixes: the full suite gives 5903 passed and 1 deselected; `ruff check .`
  is clean.
- Merge risk: Low. Only `title_model: kiro` reaches the new path, and the default stays
  Bedrock. Its worst failure is a session keeping its ID, with a WARNING line. The key stays
  out of argv, logs, errors and titles (tested). At most 2 title containers run at once,
  each bounded at 40 s.

## Outcome

`orchestrator.title_model: kiro` titles sessions with Kiro on `agent.subagents.kiro.light`,
through a one-shot `archie:latest` container (`kiro_titles.py`), with credits and cost in the
log line. Catalogue models are unchanged.

Verified:
- The full suite gives 5903 passed and 1 deselected (the pre-existing hang), and `ruff check`
  is clean.
- Fixtures captured from real kiro-cli 3.1.0.
- `kiro_titles.complete` run with real kiro-cli and the real `SCRIPT` (docker prefix
  stripped) returned a clean title for about 0.03 credits.
- An injection probe showed the title agent runs no tools.

Not verified:
- The `docker run` wrapper itself, and the stored-credential lookup on the host. This
  session container has neither docker nor host-store access. M3 is the user's host smoke
  test.

PR: https://github.com/simon-downes/archie-nexus/pull/47
CI: none (no checks configured on the repository)

## Follow-ups

- Investigate the hanging `test_question_call_failed_by_kiro_clears_it` (unrelated to this build).
