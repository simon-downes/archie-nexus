# 124 — Web UI: form and save conventions for editing pages

Status: done
Branch: build-it/124-web-ui-form-conventions (base: main @ 8f4327f)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/124-web-ui-form-conventions

## Objective

GitHub #101. Add the shared form behaviour and components that the coming Settings (#102)
and plugin (#83) pages will use, so every editing page saves, reports errors and guards
unsaved changes the same way. Nothing real is configured here: a working example form on
`/design` demonstrates every rule, with and without htmx.

## Context

- Issue #101 lists the scope: land the dialog-centring fix (`a83bae6` on `mock/config-ui`),
  set htmx `responseHandling` (2xx and 422 swap, other 4xx/5xx are errors), the form
  pattern (POST to own URL; 303 or 422 without htmx; re-rendered page + `hx-select` with
  htmx; `hx-preserve` for typed secrets), a sticky save bar with dirty tracking and a
  `beforeunload` prompt in `static/ui/ui.js`, an error summary plus per-field errors
  matched by dotted path, macro changes (`field` error lists, masked-secret placeholder,
  `min`/`max`/`step`; `dialog` `submit_attrs`; new save-bar and error-summary macros), a
  helper turning msgspec `Meta(ge, le)` constraints into input attributes, docs in
  `docs/web-ui.md`, and an example on `/design`. Everything runs under `VIEWER_CSP`.
- Shared context: brain doc `projects/archie/nexus-roadmap/config-in-db.md` (interaction
  rules, validation error contract: errors are `(path, message)` pairs, path is the dotted
  msgspec field path, form field `name`s are those paths, a save is all-or-nothing).
- Reference: the `mock/config-ui` branch (`templates/mock/_fields.html`,
  `templates/mock/plugin.html`, `static/mock/mock.{js,css}`, `mock_config_web.py`). Not
  copied verbatim.
- Codebase: macros in `orchestrator/src/archie_orchestrator/templates/ui/components.html`;
  shell `templates/ui/base.html` (htmx 2.0.11 config in a `<meta name="htmx-config">`);
  `static/ui/ui.css` layers (`archie.components` for macro classes); `static/ui/ui.js`
  (dialog opener only); `/design` is `design_web.py` + `templates/ui/design.html`, routed in
  `pages.py`; render tests in `tests/test_web_design.py`. `web._viewer_response` sets
  `VIEWER_CSP`. The access middleware requires `Origin` on unsafe browser requests and
  answers an unauthenticated htmx request with 401 + `HX-Redirect`.
- Constrained schema fields today: `shared/src/archie_shared/schemas.py`
  (`max_concurrent` 1–10, `percent` 50–95, `tokens >= 64000 | None`, floats `>= 0`).

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none (`.venv-archie` is gitignored)
- Failing before this work: none (`scripts/dev test`: 6940 passed; ruff clean)
- Browser checks: `agent-browser` against `/tmp/preview-124/serve.py` (outside the repo;
  patches `access.resolve_user` to an admin, `host_allowed` and `origin_allowed`, loads a
  test credentials key, sets `app.state.config`, runs uvicorn with `lifespan="off"`),
  started from the worktree with `nohup scripts/dev run python /tmp/preview-124/serve.py &`,
  port 8765; stopped with `pkill -f '[p]review-124/serve.py'` in a separate shell call (the
  pattern matches a command line that names the script). `PREVIEW_FAIL=1` makes every POST
  answer 500. No htmx: `agent-browser network route '**/htmx.min.js' --abort`. Network
  failure: `network route '**/design' --abort` after the page has loaded. Confirmed: `GET
  /design` returns 200, and a `POST /design` with `Origin: http://127.0.0.1:8765` passes the
  middleware (405 before the route exists).
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`,
  `plans/070-build-nexus-plugins.md` (untracked in the main checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How pages get the htmx form wiring | Two more macros: `swap_region(id)` (the element htmx swaps) and `edit_form(action, …)` (form + error summary + fields + save bar) | Only `save_bar` and `error_summary`, attributes hand-written per page | Six attributes per form would drift between #102 and #83; the plugin page needs a swap unit wider than the form, so the two are separate | user Q1 |
| D2 | Where the example form posts | `POST /design` (its own URL); `POST /design/example/reset` for the confirmation | A separate `/design/form` page | The issue puts the example on `/design`, and the rule is "a form POSTs to its own URL"; a destructive action gets its own sub-URL, as the mock's `/disable` does | self |
| D3 | Example state | In-memory module state in `design_web.py`, reset on restart and by `design_web.reset_example()` (used by the reset route and an autouse test fixture); the secret is kept only as its mask, `demo_••••<last 4>` | Stateless (a no-htmx save would show the defaults again); storing in the database | The example must show saved values after a 303 without touching real config | self |
| D4 | Who may post the example | Any logged-in user, like `GET /design` | Admin only | It holds sample data only; nothing real changes | self |
| D5 | "✓ Saved" without htmx | The 303 goes to the handler's `redirect` URL with `saved=1` added to its query (other params kept, fragment kept); the GET renders the saved state when `saved=1`. The example redirects to `/design#c-form` (dropping `?scheme`) | A flash cookie | No new state mechanism; the mock does the same; a reload showing "Saved" again is harmless | self |
| D6 | Dirty state after a 422 | The re-rendered form starts dirty ("Unsaved changes", leave prompt armed) | Start clean, as the mock does | Nothing was saved, so leaving would lose the user's input | self |
| D7 | Shape of errors in templates | One shape everywhere: `errors`, a list of `(path, message)` pairs, passed to `edit_form`, `error_summary` and each `field`; a field picks the messages whose path equals its `name` | A path → messages mapping built in Python | It is the contract's own shape (brain doc), so pages pass #100's result straight through | self |
| D8 | Summary link text | `labels`, a path → label mapping from the page; an error whose path has no label shows unlinked. Links target `#field-<path>`, so fields in a save form keep the default id (documented) | Labels inside the error pairs; an id mapping | The contract is `(path, message)`; labels are the page's knowledge; one id rule is simpler than a second mapping | self |
| D9 | Typed secrets on a 422 | A secret field renders `hx-preserve` only when `errors` is non-empty, so htmx keeps the typed input; a success swaps in an empty input with the new mask. Without htmx the 422 page always clears a typed secret (documented) | Echoing the secret back; JS that copies values | The issue names `hx-preserve`; the server never renders a secret value | self |
| D10 | Masked-secret placeholder | `field(..., mask="<stored hint>")` renders the hint verbatim as the placeholder and implies `is_set` (Set badge, "Leave it empty…" hint) | Formatting the hint in the macro; dropping the Set badge | #83 owns the stored hint format; the badge keeps the state readable where placeholders aren't announced | self |
| D11 | Constraint helper shape | `forms.constraint_attrs(struct_type, path) -> dict[str, str]` (min/max/step for numbers, minlength/maxlength for strings), passed as `attrs`; also a Jinja global. `field` also gains `min`/`max`/`step` params for limits that don't come from a struct | Only named params | Manifest settings fields (#83) carry plain min/max values, not structs; struct-backed fields get every constraint from one call | self |
| D12 | Server response helper | `forms.save_response(request, template, context, *, errors, redirect)`: errors → 422 page; htmx → 200 page with `saved=True`; else 303 to `redirect` with `saved=1`. Pages render through `web._viewer_response`, so both carry `VIEWER_CSP` | Each handler branching itself | One place for the 303/422/200 rule that #102 and #83 both need | self |
| D13 | Failed htmx requests (other 4xx/5xx, network) | `ui.js` writes "Not saved …" into the save status of the request's save form, or, for a request from elsewhere in a swap region (the reset confirmation), "That didn't work …" into the region's save status, closing the open dialog it came from (a failed reset isn't a failed save) | Silent failure (htmx default) | "Results show inline and never block" (brain doc) | self |
| D14 | Focus after a 422 | `ui.js` focuses the error summary (`tabindex="-1"`) on load and after an htmx swap | Leave focus | After an htmx swap the user is at the save bar, below the summary | self |
| D15 | Telling a plain submit from an htmx one in the leave guard | A save-form `submit` event that isn't `defaultPrevented` (htmx prevents its own) is a real navigation and skips the prompt; reset on `pageshow` | A flag cleared on `htmx:afterRequest` (mock) | Works whether or not htmx loaded, with no reliance on htmx event ordering | self |
| D16 | Example validation | A msgspec struct in `design_web.py` (`msgspec.convert`, path from the `ValidationError`) plus server-only rules: `workspace` is a text input checked against a fixed sample list (`archie`, `website`) in `design_web.py`; `api_token` must start with `demo_`. The server-only rules always run, so a 422 can list a struct error and rule errors together; msgspec reports one struct error at a time. Struct errors are rewritten as one sentence per field ("Enter a whole number from 1 to 10.", "Enter a display name."), never msgspec's text | Hand-written checks only | Shows the browser and the server enforcing the same struct limits, and a multi-error summary | self |
| D17 | Turning form fields into a document (dotted names → nested dict, toggle "on" → bool, empty → missing) | Example-only, private in `design_web.py` | A shared parser in `forms.py` now | Coercion depends on each field's type and on #100's validator; #102 adds the shared parser against the real schema (Follow-up) | self |
| D18 | Which plain submits skip the leave prompt | A save form's own submit, and a submit from a form inside a `<dialog>` (a confirmed action), when not `defaultPrevented` and not `method=dialog` | Every plain submit (the top-bar Log out would then drop edits silently) | A confirmation is an explicit choice to act; other forms may still lose edits | self |
| D19 | Failure message when the response redirects (`HX-Redirect`, e.g. the login expired) | No message; htmx follows the redirect | "Not saved (error 401)" flashes before navigating | The redirect is the response's meaning | self |
| D20 | `/design` sections for the four form macros | One `#c-form` section shows them working together; `docs/web-ui.md`'s "each macro has a section" rule gains that exception | A section per macro | They only make sense together (a save bar without a form does nothing); one live example is what the issue asks for | self |

## Requirements

Form pattern and server side

- MUST (M1): the htmx config in `templates/ui/base.html` swaps 2xx (except 204) and 422 responses and treats other 4xx/5xx as errors without swapping.
  - AC: the rendered `<meta name="htmx-config">` holds that `responseHandling` list (render test).
- MUST (M1): `forms.save_response` answers a save with errors as the re-rendered page and status 422; without errors, an htmx request (`HX-Request: true`) gets the re-rendered page with status 200 and the saved state, and a plain request gets a 303 to the redirect URL with `saved=1` added before any fragment. The 422 and 200 pages carry `VIEWER_CSP`.
  - AC: `POST /design` tests: invalid plain → 422 with summary and field errors; valid plain → 303 `Location: /design?saved=1#c-form`; valid htmx → 200 with "Saved" in the save bar; invalid htmx → 422; the 422 and 200 responses' `Content-Security-Policy` equals `VIEWER_CSP`; no 422 body contains msgspec's own wording ("Expected `").
- MUST (M1): the example saves nothing on any error (all-or-nothing) and shows the saved values on the next GET.
  - AC: an invalid POST leaves the state unchanged; a valid POST then `GET /design` renders the saved values.
- MUST (M3): `forms.constraint_attrs` turns `Meta(ge, le, gt, lt)` on int fields into `min`/`max` (gt/lt as ±1) and `step` (`multiple_of`, else `"1"`), `ge`/`le` on float fields (float `gt`/`lt` stay server-only) into `min`/`max` and `step="any"` (or `multiple_of`), `min_length`/`max_length` into `minlength`/`maxlength`, unwraps `X | None`, follows dotted paths through nested structs, and raises `KeyError` for an unknown path.
  - AC: unit tests on test structs and on `archie_shared.schemas` (`agent.compaction.percent` → min 50, max 95).

Macros

- MUST (M1): `swap_region(id)` emits an element with `id`, `hx-target="this"`, `hx-select="#<id>"` and `hx-swap="outerHTML"`.
  - AC: render test.
- MUST (M1): `edit_form` emits one `<form method="post">` with `action` and `hx-post` set to the URL, `data-save-form`, `hx-disabled-elt` on the save bar's button, then the error summary, the call block and the save bar; with errors it renders `data-dirty="true"` and "Unsaved changes".
  - AC: render tests for clean, saved and error states.
- MUST (M1): `save_bar` shows Save, an optional back link, and a `role="status"` element reading "✓ Saved" when saved, "Unsaved changes" when dirty, empty otherwise.
  - AC: render tests.
- MUST (M1): `error_summary(errors, labels)` renders nothing without errors; otherwise its own `<div class="notice tone-err error-summary" role="alert" tabindex="-1" data-error-summary>` (the `notice` macro is unchanged), "Nothing was saved. Fix this and save again:" ("these" for several), and one item per error: `<li><a href="#field-<path>">Label</a>: message</li>` when the path has a label, `<li>message</li>` otherwise.
  - AC: render tests, including an unlabelled path.
- MUST (M1): `field` shows every message in `errors` whose path equals its `name` (plus `error`), wired with `aria-describedby` and `aria-invalid`.
  - AC: render tests (one message, two messages, other paths ignored).
- MUST (M3): `field` gains `min`/`max`/`step`; gains `mask` for secrets (placeholder, implies set); a secret gets `hx-preserve` only when `errors` is non-empty; a secret still never renders a value.
  - AC: render tests for each.
- MUST (M4): `dialog` gains `submit_attrs`, applied to the Save/submit button only.
  - AC: render test.
- MUST (M4): open dialogs are centred (commit `a83bae6`).
  - AC: `ui.css` has `.ui-dialog[open] { margin: auto; }` inside `archie.components`; browser check on `/design`.

Behaviour (`static/ui/ui.js`)

- MUST (M2): editing a save form marks it dirty and shows "Unsaved changes"; leaving the page with a dirty save form triggers the browser's `beforeunload` prompt, except for the form's own plain submit and a confirmed dialog submit (D18).
  - AC: M2 Verify steps 1, 2 and 4, M4's no-htmx reset check; `node --check` passes.
- MUST (M2): a failed htmx save (non-422 error or network failure) shows "Not saved …" in that form's save status, except when the response carries `HX-Redirect`.
  - AC: browser: with `PREVIEW_FAIL=1` the status reads "Not saved (error 500)…"; with `network route '**/design' --abort` it reads "Not saved: Archie didn't respond…".
- MUST (M2): the error summary takes focus after a 422 swap and on a 422 page load.
  - AC: browser check.
- MUST (M1–M4): no inline script or `style=` attribute is added; the example works under `VIEWER_CSP`.
  - AC: `test_shell_templates_have_no_inline_styles_or_scripts` still passes and covers `design.html`; browser check shows no CSP violations in the console.

Example and docs

- MUST (M1–M4): `/design` has a `#c-form` section whose example shows dirty state, the leave prompt, a 422 with summary and field errors, a preserved typed secret, "✓ Saved", and a centred confirmation dialog ("Reset example…"), with and without htmx.
  - AC: HTTP tests for both paths; browser walkthrough with htmx.
- MUST (M4): `docs/web-ui.md` describes the form pattern, the save bar and errors, the new macros and parameters, and `ui.js`'s new behaviour.
  - AC: `docs/web-ui.md` has a "Forms and saving" section, and every new macro and parameter name appears in it or the macro table (`rg` for each name); the reviewer reads it against the code.

Out of scope: the Settings and plugin pages; moving the login pages onto these conventions;
validation on focus loss; the real stored-hint format and `(path, message)` producer (#100,
#83); a conflict-specific (stale `revision`) message.

## Design

### Overview

A page wraps its editable area in `swap_region`, and its form in `edit_form`. The form
POSTs to the page's URL. The handler validates, saves all-or-nothing, and calls
`forms.save_response`, which picks 422 / 200 / 303. With htmx the whole page comes back and
`hx-select` swaps the region; without it the browser follows the 303 or shows the 422 page.
`ui.js` adds dirty tracking, the leave prompt, error-summary focus and failure messages for
every `form[data-save-form]`.

### Code structure

Macro signatures (new or changed):

- `swap_region(id)` + call block.
- `edit_form(action, errors=[], labels={}, saved=false, back=none, submit_label="Save changes")`
  + call block (the fields). `back` is a `(label, href)` pair. It renders
  `error_summary(errors, labels)`, the call block, then
  `save_bar(saved=saved and not errors, dirty=errors|length > 0, back=back, submit_label=submit_label)`.
  It must sit inside a `swap_region`.
- `save_bar(saved=false, dirty=false, back=none, submit_label="Save changes")`.
- `error_summary(errors, labels={})`.
- `field(..., errors=[], mask=none, min=none, max=none, step=none)`, existing params kept.
- `dialog(..., submit_attrs={})`, existing params kept.

Files:

- `orchestrator/src/archie_orchestrator/forms.py` (new): `is_htmx`, `save_response`,
  `constraint_attrs`; registers `constraint_attrs` as a Jinja global on `web.templates`
  (as `brain_web` registers `brain_href`). The inline `HX-Request` checks in `web.py` and
  `brain_web.py` stay as they are.
- `templates/ui/components.html`: `field` changes; `dialog` `submit_attrs`; new
  `swap_region`, `edit_form`, `save_bar`, `error_summary`.
- `templates/ui/base.html`: `responseHandling` in the htmx config meta.
- `static/ui/ui.css` (`archie.components`): `.save-bar` (sticky to the bottom, surface
  background, top border), `.save-status` states (`data-state="saved"` ok tone,
  `"error"` err tone), `.error-summary` list, the dialog centring rule.
- `static/ui/ui.js`: save-form behaviour beside the dialog opener.
- `design_web.py`: `ExampleSettings` struct, in-memory state, `design_page` (reads
  `saved`), `design_save` (`POST /design`), `design_reset` (`POST /design/example/reset`),
  `reset_example()`; its module docstring covers the POSTs. `pages.py` routes both POSTs and its module docstring's route list
  gains them.
- `templates/ui/design.html`: `#c-form` section and contents link.
- Tests: `tests/test_web_design.py` (macro render tests, `COMPONENTS` gains `c-form`);
  `tests/test_web_forms.py` (new: `constraint_attrs`, `POST /design` flows).
- Docs: `docs/web-ui.md`.

### Data flow

- Save, htmx: form `hx-post` → handler → errors? 422 page (form dirty, summary, field
  errors, secret `hx-preserve`) : save → 200 page (`saved`) → htmx swaps `#<region>`
  → `htmx:afterSettle` focuses the summary if present.
- Save, plain: form POST → 422 page, or 303 → `GET ?saved=1` → page with "✓ Saved".
- Failure: other 4xx/5xx → `htmx:responseError` → status "Not saved (error N). Reload the
  page and try again."; network → `htmx:sendError` → "Not saved: Archie didn't respond. Try
  again." Unauthenticated htmx → the middleware's 401 + `HX-Redirect` (unchanged).

### Non-functional

- Security: all script in `ui.js` (CSP `script-src 'self'`); every echoed value goes through
  Jinja autoescape; the example never stores or renders a secret value, only its mask; POSTs
  pass the existing Origin check.

## Milestones

### [x] M1 — Save a form end to end with and without htmx

- **Approach:** add `forms.py` (`is_htmx`, `save_response`); add `swap_region`, `edit_form`,
  `save_bar`, `error_summary` macros and the `field` `errors` param; style the save bar,
  status and summary in `ui.css`; set `responseHandling` in `ui/base.html`; add the example
  (`ExampleSettings` with `display_name`, `workspace`, `notify`; in-memory state; `POST /design`) and
  the `#c-form` section. Follow the macro style in `components.html` and the handler style
  in `design_web.py`. ⚠️ Field ids must not clash with the `#c-field` section's
  (`field-name`, `field-token`, …): use distinct names (`display_name`, `workspace`,
  `notify`, later `limits.*`, `api_token`).
- **Test seam:** macro rendering through `templates.env` (`_ui` in `test_web_design.py`);
  HTTP through `AsyncClient(ASGITransport(app))`. The suite's `_login_bypass` authenticates
  as a bearer, so test POSTs need no `Origin`. An autouse fixture in `test_web_forms.py`
  calls `design_web.reset_example()`.
- **Edge cases:** unknown workspace → 422, state unchanged; empty display name → 422; toggle
  absent → `notify` false.
- **Deliverable:** the example saves, shows "✓ Saved", and shows a 422 summary and field
  errors, with and without `HX-Request`.
- **Verify:** `scripts/dev test tests/test_web_design.py tests/test_web_forms.py` passes.
- **Outcome:** `forms.py` (`is_htmx`, `just_saved`, `saved_url`, `save_response`,
  `FieldError`); the four form macros and `field(errors=)`; save-bar, status and summary
  styles; `responseHandling`; `ExampleSettings` and `POST /design` with the `#c-form`
  section. `scripts/dev test tests/test_web_design.py tests/test_web_forms.py`: 73 passed;
  ruff check and format clean. A rendered 422 (htmx) showed the summary, both field errors,
  the submitted values and `data-dirty`.

### [x] M2 — Dirty tracking, leave prompt, focus and failure messages in ui.js

- **Approach:** extend `static/ui/ui.js` per D13–D15, D18 and D19 (event delegation on
  `document`, as the dialog opener does). No inline script.
- **Test seam:** the browser (agent-browser against the Baseline harness); `node --check`.
- **Deliverable:** editing the example shows "Unsaved changes"; leaving asks; a 422 focuses
  the summary; failures show in the save bar.
- **Verify:** `node --check orchestrator/src/archie_orchestrator/static/ui/ui.js` exits 0.
  Browser (`--no-auto-dialog` where a prompt must be seen), each observed:
  1. typing in Display name → the status reads "Unsaved changes";
  2. `agent-browser open /design` again while dirty → a `beforeunload` dialog appears;
  3. Save with an unknown workspace → 422 swap, `document.activeElement` is
     `[data-error-summary]`, status still "Unsaved changes";
  4. Save valid values → status "✓ Saved", no leave prompt on navigating away;
  5. `PREVIEW_FAIL=1` → "Not saved (error 500)…"; `network route '**/design' --abort` →
     "Not saved: Archie didn't respond…";
  6. `agent-browser console` shows no CSP violations.
- **Outcome:** `ui.js` gains the save-form block (dirty tracking, leave guard, summary
  focus, failure messages). `node --check` exits 0. Browser, all observed: (1) typing →
  "Unsaved changes", `data-dirty="true"`; (2) clicking the brand link while dirty →
  agent-browser reported "A JavaScript beforeunload dialog is blocking the page"; (3)
  unknown workspace → URL unchanged, one `#design-example`, focus on the summary, status
  still "Unsaved changes", typed name kept; (4) valid save → "✓ Saved", then leaving
  navigated with no prompt; (5) `network route --abort` → "Not saved: Archie didn't
  respond. Try again."; `PREVIEW_FAIL=1` → "Not saved (error 500). Reload the page and try
  again."; (6) no CSP messages in the console. D19 needs no code: htmx 2.0.11 follows
  `HX-Redirect` and returns before its error handling (checked in `htmx.min.js`).

### [x] M3 — Secrets and constraint attributes

- **Approach:** `field` gains `mask`, `min`/`max`/`step`, secret `hx-preserve` on errors;
  `forms.constraint_attrs` + Jinja global; the example gains `limits.sessions` (int 1–10),
  `limits.percent` (int 50–95) and `api_token` (secret, `demo_` prefix rule, stored as a
  mask). msgspec type and range errors map to their path with a rewritten sentence.
- **Test seam:** `constraint_attrs` directly; macros through `templates.env`; HTTP.
- **Edge cases:** out-of-range number via a plain POST → 422 on that path; empty token →
  keeps the stored mask; bad token → 422, mask unchanged.
- **Deliverable:** number inputs carry the struct's limits; the secret shows its mask and
  survives a 422 under htmx.
- **Verify:** `scripts/dev test tests/test_web_design.py tests/test_web_forms.py` passes;
  browser: type a token, trigger a workspace error, the token is still typed.
- **Outcome:** `forms.constraint_attrs` (+ Jinja global); `field` gains `mask`,
  `min`/`max`/`step` and secret `hx-preserve` on errors; the example gains
  `limits.sessions`, `limits.percent` (`ExampleLimits`) and `api_token` (mask
  `demo_••••<last 4>`, kept outside the struct). The range messages are built from
  `constraint_attrs`, so input limits and messages share the struct. `scripts/dev test
  tests/test_web_design.py tests/test_web_forms.py`: 99 passed. Browser: typed
  `demo_typed5678`, saved with workspace `nowhere` → one summary item, the token still
  typed; then saved with `archie` → "✓ Saved", input empty, placeholder `demo_••••5678`,
  Set badge; `limits.sessions` has `max="10"`.

### [x] M4 — Confirmation dialog, centring fix and docs

- **Approach:** cherry-pick `a83bae6`; `dialog` gains `submit_attrs`; the example region
  gains "Reset example…" (`danger outline`) opening a `ui.dialog` with
  `action="/design/example/reset"` (the no-htmx path), `submit_variant="danger"` and
  `submit_attrs={"hx-post": "/design/example/reset"}`. The dialog sits inside the
  `swap_region` and outside `edit_form` (forms can't nest), so it inherits the region's
  target and select. `design_reset` calls `reset_example()` (htmx → 200 page; plain → 303
  `/design#c-form`). Update `docs/web-ui.md`.
- **Test seam:** macros through `templates.env`; HTTP.
- **Deliverable:** the confirmation dialog opens centred and resets the example either way.
- **Verify:** `scripts/dev test tests/test_web_design.py tests/test_web_forms.py` passes;
  browser: the open dialog's bounding box is vertically centred in the viewport (top and
  bottom gaps within a few px), and confirming swaps the region back to the defaults; with
  htmx blocked, confirming while dirty navigates without a leave prompt.
- **Outcome:** cherry-picked `a83bae6` (as `ce3e37f`); `dialog(submit_attrs=)`; "Reset
  example…" and its dialog in the region; `design_reset` and its route; "Forms and saving"
  in `docs/web-ui.md` plus the macro table, field and parts-table updates (`rg` finds every
  new macro and parameter name). `scripts/dev test tests/test_web_design.py
  tests/test_web_forms.py`: 104 passed. Browser: the open dialog's top and bottom gaps are
  214px each; confirming reset (htmx) restored "Archie" with no open dialog and the URL
  unchanged. With `htmx.min.js` aborted (`typeof htmx` is `undefined`): a 422 page loaded
  with focus on the summary and `data-dirty`; a valid save went to
  `/design?saved=1#c-form` with "✓ Saved"; confirming reset while dirty navigated to
  `/design#c-form` with no prompt and the defaults back.

## Deviations

## Risks

- `hx-preserve` keeps the old input element, so a preserved secret keeps its old ARIA
  attributes (`aria-invalid`) even when its own error changed. Visual state comes from the
  wrapper, which is swapped.
- The save status is replaced by the swap, so a screen reader may not announce "✓ Saved"
  (a live region inserted with its text). Not verified with a screen reader.
- htmx attribute inheritance (`hx-target="this"`, `hx-select`) from the region to its forms
  is assumed from htmx 2's defaults, as the mock used it; the browser check confirms it.

## Review

- Plan review pass 1: Fixed the ❌ (browser harness unnamed: added the Baseline harness
  `/tmp/preview-124/serve.py`, confirmed serving `/design`, and M2's numbered
  observations). Fixed every ⚠️: failure and docs ACs made checkable; macro signatures
  listed under Code structure; D17 (form parsing stays example-only); D16 states that the
  server-only rules always run; D18 (confirmed dialog submits skip the leave prompt).
  Fixed every ℹ️: D3 `reset_example()` and fixture; D5 redirect query rule; D8 default-id
  rule; int `multiple_of` → `step`; test POSTs need no Origin; `pages.py` docstring;
  existing `HX-Request` checks stay; M4 dialog `action` and placement; D19 (`HX-Redirect`
  shows no failure message); the `field` MUST split by milestone.
- Plan review pass 2: one ❌, fixed: the harness didn't patch `access.origin_allowed`, so
  browser POSTs would get 403; now patched, and a POST with `Origin: :8765` reaches the
  router (405 before the route exists). ⚠️ fixed: D20 (one `#c-form` section for the four
  form macros, docs rule updated); D13 covers a failed reset (region status, dialog
  closed); D16 names the workspace source (fixed list, text input) and the rewritten
  sentences; D12 renders through `_viewer_response`, with a CSP AC. ℹ️ fixed:
  `error_summary` writes its own notice markup; `design_web.py` docstring; D9 no-htmx
  behaviour documented; msgspec-wording AC; summary item shape; D3 mask format; every MUST
  tagged with its milestone. Stopped after two passes.
- Code review: 1 round, `general` and `risk` in parallel (`risk` ran because the change
  takes form input, handles a secret's mask, and adds macro and `forms.py` interfaces
  that #102 and #83 build on). `risk`: no findings (checked the htmx config against the
  vendored default, the Origin and auth rules for the new POSTs, escaping, the token
  never rendered, `saved_url` fed only server constants). `general`: three ℹ️ and one ❓,
  all agreed and fixed: four tests asserted on `design_web._example` and now check a
  follow-up `GET /design`; `hx-disabled-elt="find button[type=submit]"` disabled only the
  first submit button (htmx `find` uses `querySelector`), now `find .save-bar button`;
  the "That didn't work …" wording for a failed non-save request was deliberate (a failed
  reset isn't a failed save) and is now in D13 and `docs/web-ui.md`. No ❌, so no second
  round. After the fixes: `scripts/dev test tests/test_web_design.py
  tests/test_web_forms.py` 104 passed; ruff clean.
- Spec check: every MUST traces to code and a passing test or a recorded browser
  observation (milestone Outcomes); no change lacks a requirement.
- Merge risk: Low: the only behaviour change outside the new example is that htmx now
  swaps 422 responses, and no existing handler returns 422; the `field` and `dialog`
  changes are additive (new parameters with old defaults) and the full suite passes.

## Outcome

Delivered #101's shared form conventions: `forms.py` (`save_response`, `saved_url`,
`just_saved`, `is_htmx`, `constraint_attrs`), the `swap_region`, `edit_form`, `save_bar`
and `error_summary` macros, `field` errors/mask/limits/`hx-preserve`, `dialog`
`submit_attrs`, htmx `responseHandling`, the dialog centring fix, `ui.js` save-form
behaviour, a working example at `/design#c-form` with a reset confirmation, and the
"Forms and saving" docs. Evidence: `scripts/dev test` 6990 passed (baseline 6940); `ruff
check` and `ruff format --check` clean; `node --check ui.js` clean; browser walkthroughs
with and without htmx recorded in M2–M4. Not verified: screen-reader announcement of the
save status after a swap (see Risks); behaviour in browsers other than headless Chromium
156.

PR: https://github.com/simon-downes/archie-nexus/pull/105

## Follow-ups

- #102: a shared form-to-document parser (dotted names, toggles, empty values) against the
  real schema (D17).
- A conflict-specific message for a stale `revision` (#100/#102).