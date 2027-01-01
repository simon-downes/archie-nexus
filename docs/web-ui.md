# Web UI design system

The orchestrator's web pages share one shell, a shared foundation stylesheet and one set of Jinja macros. Page areas add layered styles only for layout that is not a shared component. `/design` renders every foundation and component from those macros with sample data, in light or dark mode (`?scheme=light`, `?scheme=dark`). This document gives the rules behind them.

| Part | Path |
| --- | --- |
| Shell | `orchestrator/src/archie_orchestrator/templates/ui/base.html`; `ui/minimal.html` for pages shown before login |
| Macros | `templates/ui/components.html`, imported as `{% import "ui/components.html" as ui %}` |
| Styles | `static/ui/ui.css`, loaded after the vendored `static/vendor/nimble.min.css` |
| Behaviour | `static/ui/ui.js` (opens dialogs; save forms) |
| Form handling | `forms.py` (`save_response`, `form_value`, `constraint_attrs`) |
| Style guide | `templates/ui/design.html`, `static/ui/design.css`, `design_web.py` |

The stack is nimble.css, htmx and plain JavaScript, with no build step. Every page on the shell is served under `VIEWER_CSP` through `web._viewer_response`, so templates carry no `style=` attributes and no inline scripts. The CSP is also what stops a `javascript:` URL from running: the macros escape `href` values but don't check their scheme, so build links to external data (plugin URLs, for example) from checked values.

## Layers

nimble.css styles plain HTML in its own cascade layers. `ui.css` declares its layers after nimble's, so a later layer wins whatever the selector's specificity:

1. `archie.tokens`: custom properties (`--ui-*`), and the `--nc-*` nimble settings we change.
2. `archie.base`: element defaults such as type, headings, code, control height, the select fixes and helper classes.
3. `archie.components`: the classes the macros emit.
4. `archie.pages`: page-specific rules, in the page's own stylesheet.

Every rule goes in one of these layers. A page stylesheet wraps its rules in `@layer archie.pages { … }`. Don't write unlayered rules: they beat every layer and bring back specificity fights. Keep nimble unmodified, and override it in a layer.

## Type

- **One sans for the interface:** nimble's `system-ui` stack (`--ui-font`).
- **Monospace (`--ui-mono`, the `.mono` class, `<code>`) only for what a user might copy:** code, commands, paths and IDs. Don't use it for numbers, dates, model names, labels or table cells in general.
- **Numbers use tabular numerals.** Tables do this automatically; elsewhere add `.num`, which also right-aligns.
- **Sizes come from the scale only:**

| Token | Size | Use |
| --- | --- | --- |
| `--ui-text-xl` | 1.5rem | page title (`h1`), stat values |
| `--ui-text-lg` | 1.25rem | section heading (`h2`), dialog title |
| `--ui-text-md` | 1rem | body text, `h3` and below, form controls |
| `--ui-text-sm` | 0.875rem | tables, navigation, labels, hints, metadata |
| `--ui-text-xs` | 0.75rem | badges and tags only |

- **Weights:** 400; `--ui-weight-medium` (500) to set a name apart from its neighbours without bolding it, such as folders in the brain tree; and `--ui-weight-strong` (600) for headings, labels and emphasis.

## Casing and wording

Use sentence case everywhere: headings, labels, buttons, table headers, navigation, badges. Nothing is set in capitals, and `ui.css` has no `text-transform: uppercase`. Use acronyms and proper names as written (OAuth, GitHub). Button labels are verbs ("Save", "Connect", "Configure"). A notice says what happened and what to do next.

## Spacing and layout

Padding, gaps and margins use `--ui-space-1` to `--ui-space-8`, which are 0.25, 0.5, 0.75, 1, 1.5, 2, 3 and 4rem. The page column is up to 80rem wide (`--nc-content-width`). Prose is limited to `--ui-reading-width` (46rem). The helpers are `.stack` (vertical rhythm), `.cluster` (a wrapping row with gaps), `.narrow` (a 28rem column for a single form or message, as on the login pages), `.muted` and `.text-sm`. A short list of labelled values is `<dl class="facts">`.

## Controls

- **One height for every single-line control:** inputs, selects and buttons are `1.5em + 2 × --nc-control-padding-block + 2px`. That is 42px by default. Inside `.compact` (filter bars, the top bar) it is about 33px at 0.875rem.
- **Buttons are `<button>`, or `<a class="nc-button">` for links.** Don't use `<input type="submit">`, because nimble's sizing skips it. Buttons use nimble's `min-height`, so a wrapping label can grow; single-line inputs and selects get a fixed height, because a date input's picker otherwise makes it taller than its neighbours. Multi-line selects (`multiple`, `size`) and textareas keep their natural height.
- **Labels are siblings:** `<label for>` followed by the control. Don't wrap the control in the label (toggles are the exception). nimble makes a control inside a label `display: block`, which breaks the customisable select's chevron. `archie.base` also fixes that case and draws the chevron in the text colour, so it shows in dark mode.
- **Button variants:** primary (the default, one per view), `secondary`, `outline`, `secondary outline` (a neutral outline for quiet actions such as log out) and `danger` (destructive actions, also `danger outline`).

## Colour

Colours come from nimble's surfaces and text (`--ui-text`, `--ui-muted`, `--ui-border`, `--ui-surface`, `--ui-surface-2`, `--ui-surface-3`, `--ui-accent`). Status uses five tones: `neutral`, `info`, `ok`, `warn` and `err`. Each is a `light-dark()` value, so `color-scheme` switches every colour. nimble's `data-theme="light|dark"` on `<html>` forces a scheme. A component takes a tone through a `tone-<name>` class, which sets `--tone`. Charts colour their series with `--ui-chart-1` to `--ui-chart-6` in order. `insights.js` resolves a token to an `rgba()` value through a probe element and a 1×1 canvas, because Chart.js can't read `light-dark()`. Colour only reinforces meaning, so the text must make sense without it.

## Values

An unknown value shows as an em dash (`{{ value | dash }}`). `0` is a real value and shows as `0`. If a backend doesn't report a figure, pass `None`, not `0`. Format numbers with the existing filters (`tokens`, `usd`), and put units in the column header or after the value.

## Components

Each macro in `templates/ui/components.html` has a section on `/design` (`#c-<name>`), except the four form macros (`swap_region`, `edit_form`, `save_bar`, `error_summary`), which only work together and share the working example in `#c-form`. These shapes are shared:

- `tone`: `neutral`, `info`, `ok`, `warn` or `err`.
- items for `subnav` and `crumbs`: `(label, href)` pairs. The current breadcrumb has `href` `None`.
- `columns` for `table`: `{"label": str, "num": bool}` dicts. Numeric cells get `class="num"`.
- `options` for select fields: `(value, label)` pairs.
- `groups` for select fields: `(group label, options)` pairs, each rendered as an `<optgroup>` after `options`.
- `errors` for forms and fields: `(path, message)` pairs, where `path` is the field's dotted `name` (see Forms and saving).

| Macro | Use |
| --- | --- |
| `button(label, variant, type, href, attrs)` | an action, or a link styled as one |
| `page_header(title, description)` + call block | every page's title, a one-line explanation and its actions |
| `subnav(items, current, label)` | views within one area |
| `crumbs(items)` | the path to a nested page |
| `table(columns, rows, caption, empty)` + `call(row)` | data tables; the call block renders one row's cells |
| `badge(text, tone)` | a short status |
| `tag(text, count)` | a name such as a model or brain tag |
| `notice(text, tone, role)`, or a call block | a message about the page or an action; `role="status"` for a result, `role="alert"` for an error |
| `empty(title, hint)` | a list or pane with nothing in it |
| `stat(label, value, hint)` inside `<dl class="stats">` | headline figures |
| `field(name, label, type, …, errors, mask, min, max, step, groups)` | a labelled control with hint and errors (`aria-describedby`, `aria-invalid`) |
| `filter_bar(action, reset_href, label)` + call block | a GET form of compact fields, with Apply and Reset |
| `dialog(id, title, description, action, method, submit_label, danger_action, danger_label, submit_variant, submit_attrs)` + call block | a modal form or message; `submit_variant="danger"` for a confirmation whose submit is the destructive action; `submit_attrs` adds attributes (such as `hx-post`) to Save only |
| `swap_region(id)` + call block | the part of an editing page htmx replaces after a POST from inside it |
| `edit_form(action, errors, labels, saved, back, submit_label)` + call block | an editing page's form: error summary, the fields, save bar |
| `save_bar(saved, dirty, back, submit_label)` | the form's one Save, an optional back link, and its status |
| `error_summary(errors, labels)` | what a failed save got wrong, linked to the fields |

Classes without a macro style HTML that something else produces: `.prose` styles rendered Markdown, such as brain entries. Code colours inside `.prose` come from the generated `pygments.css`.

Field types are `text`, `email`, `password`, `number`, `date`, `search`, `textarea`, `select`, `toggle` (a `role="switch"` checkbox) and `secret`. `attrs` adds attributes but can't override the id, name or ARIA wiring. Select values compare as strings. `groups` adds `<optgroup>`s after the plain `options`, for a long list that reads better in sections (the model pickers on Settings › Agents group by provider). A secret field is write-only. It shows whether a value is set and renders an empty password input with `autocomplete="new-password"`, so browsers don't fill in a saved login password. It never renders a value, even one passed through `attrs`. When a value is set, it says that leaving the input empty keeps the current value, so a handler must treat an empty secret as "no change". `mask` is the secret's stored hint (for example `ATATT••••Q8vk`): the input shows it as its placeholder, and it counts as set. `min`, `max` and `step` set those attributes over `attrs`. `errors` is the form's list: the field shows the messages whose path equals its `name`, after `error`, one per line.

Transcript rows: the session log viewer draws each tool call as the TUI does, two lines from `tool_rows.tool_row` (`shared/src/archie_shared/tool_rows.py`), in the `tool_lines` macro of `templates/viewer/_nodes.html`, styled in `static/logs/logs.css`. Use the same row model wherever a page lists tool calls.

## Forms and saving

Every editing page follows these rules, so pages behave the same. `/design#c-form` shows them working, with and without htmx.

- **One form, one Save.** A page or tab is one `edit_form` with one sticky save bar. Per-section Save buttons aren't used.
- **POST to the page's own URL.** The handler validates the whole submission and saves it all or nothing, then answers with `forms.save_response`:
  - errors: the re-rendered page with status 422;
  - saved, with htmx: the re-rendered page with status 200 and "✓ Saved" in the save bar;
  - saved, without htmx: a 303 back to the page with `saved=1` added to the query (`forms.just_saved` reads it on the GET).
- **htmx swaps the region.** The form sits in a `swap_region`, whose `hx-target="this"` and `hx-select="#<id>"` its forms inherit, so htmx swaps the region from the full page that comes back. Put anything that changes with a save in the region, such as a status or a confirmation dialog. `templates/ui/base.html` sets htmx's `responseHandling`: 2xx (except 204) and 422 swap; any other 4xx or 5xx is an error and doesn't swap.
- **Errors** are `(path, message)` pairs. A path is the dotted field path in the document (`agent.compaction.percent`), and the form field's `name` is that path. Pass the same list to `edit_form` and to every `field`. The error summary links each error to `#field-<path>` when `labels` has a label for its path, so fields in a save form keep their default id. A message is one plain sentence saying what to enter. The pairs are `FieldError`, defined in `archie_shared.config_errors`; the config API (`PUT /api/config/...`) answers a rejected save with the same paths and messages as `errors: [{path, message}]`, so a Settings page can show them without translation.
- **Reading the form.** `forms.form_value(form, fields)` turns the submitted fields into a nested document value, where a dotted `name` nests (`agent.compaction.percent` becomes `{"agent": {"compaction": {"percent": ...}}}`). Each field is a `(path, kind)` pair. `text` is the stripped string; `optional` is the string or `None` when empty; `lines` is one item per non-empty line; `toggle` is whether the field was submitted. A field missing from the form is left out of the value, except a toggle. Values aren't converted here: the document's validation does that, so a type error carries the field's path.
- **Limits match the server.** `constraint_attrs(Struct, path)` (a template global) turns the struct field's `msgspec.Meta` limits into `min`, `max`, `step`, `minlength` and `maxlength`; pass it as the field's `attrs`. Rules that depend on context stay server-only.
- **Secrets** are never rendered. After a 422 a secret input carries `hx-preserve`, so htmx keeps what the user typed; without htmx the 422 page clears it. A saved secret shows its stored hint through `mask` (the `credentials.hints` column; see [Field hints](auth-credentials.md#field-hints)).
- **Unsaved changes.** `ui.js` marks a save form dirty on the first edit and shows "Unsaved changes". Leaving the page while a save form is dirty brings up the browser's prompt. The form's own plain submit, and a confirmed action submitted from a dialog, don't. A form re-rendered with errors starts dirty, because nothing was saved. There is no Discard button.
- **Results show inline.** "✓ Saved" appears in the save bar. After a 422 the error summary takes focus. If htmx gets another error status or no response, the save bar says so: "Not saved …" for the form's own Save, and "That didn't work …" for another request from its region, such as a confirmation, whose dialog closes. Save is disabled while htmx sends the form. Dialogs are only for destructive confirmations; nothing opens a dialog or navigates after a save.

## Settings pages

`/settings` edits the `core` config document, and the plugin pages under it edit the `plugin:<id>` documents. The handlers are in `settings_web.py` (the Plugins tab and the plugin pages are in `plugins_web.py`), the templates in `templates/settings/` and the styles in `static/settings/settings.css`. The tabs are General, Agents, Providers, Plugins, Host and History; [config.md](config.md#changing-the-database-keys-in-settings) lists each tab's keys.

- **One tab, one form.** General, Agents and Providers are each one `edit_form` inside the `settings-main` `swap_region`. The tab's fields are declared in `settings_web.py` (`GENERAL`, `AGENTS`, `REGION`). A field's `name` is its dotted `core` path, and `forms.form_value` reads the submission with each field's kind.
- **A hidden `revision`.** The form carries the `core` revision it was rendered from. A save against a newer revision is a 409 page that says the settings changed and asks for a reload; nothing is written.
- **A tab writes only its own fields.** They are laid over the stored value, and a field equal to its code default that wasn't stored before is left out, so a later change to that default still applies.
- **Members read, admins write.** Members see every tab read-only, with no form. Every POST needs an admin.
- **Providers.** Secrets show only their stored hints, and an empty secret keeps the stored value. A provider whose credential changes needs every field, and nothing is saved unless the region and every changed credential are valid. Each stored provider has a status cell that loads itself: `hx-get="/settings/providers/<id>/status"` with `hx-trigger="load"`. The cell sets its own `hx-target` and `hx-select`, because the ones the `swap_region` sets are inherited and would pick the wrong part of the fragment. The check behind it is in `provider_checks.py`; it runs only when the tab loads, never in the background.
- **Host and History** are read-only for everyone. History lists the latest 200 `config_history` rows, newest first, with one line per changed setting.
- **Plugins.** The tab is a card per plugin (title, Enabled or Disabled pill, summary, a Configure button, View for a member), and each plugin has its own page at `/settings/plugins/{id}`, with Enable and Disable… beside its status. The routes are registered before `settings_web`'s, so `/settings/plugins` never reaches its tab loop; the templates are `templates/settings/plugin.html` and `_plugin_account.html`, and `static/settings/plugin.js` runs the OAuth Connect flow. A page is one `edit_form` with a Credential row, a Settings row and a Tool access row, and its form names are the `plugin:<id>` document paths (`settings.<field>`, `policy.<read|write>.enabled`, `policy.<read|write>.scope[.<sub>]`), plus `credentials.<id>.<field>` and `oauth_client.*`. Each control is generated from the manifest field's type, and its number limits from the compiled struct through `constraint_attrs`. Enable posts straight to `/settings/plugins/{id}/enable`, and Disable… is a confirmation dialog that posts `/settings/plugins/{id}/disable`; both sit in the swap region, outside the edit form. Members read the same pages with no form, and every POST needs an admin. See [Plugin pages](plugins.md#plugin-pages) for what the page shows and does.

## Tasks pages

`/tasks` lists tasks, each task has a page, and `/tasks/new` creates one. The handlers are in `tasks_web.py`, the templates in `templates/tasks/` and the styles in `static/tasks/tasks.css`; the rules behind them are [Tasks](architecture.md#tasks). Any logged-in user may use these pages, and they act through `TaskService`, the service behind `/api/tasks`. Task text comes from agents, so every template escapes it. The one exception is the last reply, which goes through `markdown()` (raw HTML is escaped there).

- **List.** Five sections, each shown only when it has tasks: Pending approval and Queued (oldest first, the start order), Needs attention (a session that is `blocked` or in `error`, an `idle` one with a finished turn not yet seen, or a task whose prompt was not delivered), Running (`starting`, `working`, seen `idle`, `stopping`) and Recently ended (the 20 most recently started). Attention and Running list the latest started first. A row shows the task, title, workspace, state badge, creator and a note: the reason a start failed, the undelivered notice, or the last reply cut to 500 characters. Logs are read only for the rows shown that have a session.
- **A task page** is the approval card while the task has no session, and afterwards its facts (state, session link, workspace, backend, tier, model, creator, approver, start time), the last reply and the prompt. The header has Approve (pending tasks only), Run again and Delete, each a plain one-button form that answers 303 to the task or copy. An action the service refuses (for example editing a started task) shows the task's page with the reason and the 409 status; an unknown id is a 404 page.
- **The approval card** is one edit form that follows [Forms and saving](#forms-and-saving): it posts to the page's own URL and answers 422, 200 (htmx) or 303 `?saved=1`. Its save bar has Save, which clears the approval if anything changed, and Save & approve, a submit button named `approve` with value `1`, which saves and approves in one write. A task an agent made from a session that read web, mail, chat or tracker content carries a warning above the card to check the prompt first; a failed start shows its reason.
- **New task** is a plain form (no htmx) that posts to `/tasks/new` with Create and Create & approve (`approve=1`). A created task redirects to its own page; invalid fields give a 422 page with every field's error.
- **Delete** removes a task at once unless its session is live. Then the page's Delete… button opens a dialog, naming the session and saying it keeps running, whose form posts `confirm=1` to `/tasks/{id}/delete`. A POST without `confirm=1` for such a task answers a confirmation page instead of deleting.
- **Template helpers.** Importing `tasks_web` registers on the shared template environment the globals `task_badge` (state to a badge label and tone), `task_live` (whether the session is running), `task_ref` (`T-<id>`) and `textarea_value` (keeps a prompt's leading newline, which HTML drops), and the filter `when` (the shared relative-time formatter, `web._fmt_activity`). The shared pieces are in `templates/tasks/_macros.html`.

## Dialog or page

Use a dialog to edit one thing with a few fields, over the list it belongs to. Use a page when the settings need more room, have several sections, or link to further pages, as a plugin's do: Settings › Plugins lists cards, and each plugin has its own page.

- **Opening:** a button with `data-dialog-open="<id>"` opens `<dialog id="<id>">` (`ui.js`). Esc closes it.
- **Form dialogs:** with `action`, one form wraps the body and footer. Save is the form's first submit button, so Enter saves, and Cancel uses `formmethod="dialog" formnovalidate`. A destructive action, such as Remove, is `danger_action` (its URL). It posts the same form from the footer's far left, so it isn't a second form nested in the first. Don't put submit buttons in the body: one before Save would take over Enter.

## Adding a component

1. Add the macro to `components.html`, with a comment saying what it is for and the shapes it takes.
2. Style its classes in `ui.css` under `archie.components`, using tokens only.
3. Add a `#c-<name>` section and a contents link to `design.html`.
4. Add render tests to `tests/test_web_design.py`.

## Moving a page onto the shell

1. Extend `ui/base.html`, or `ui/minimal.html` before login.
2. Set `active_nav` (`running`, `tasks`, `logs`, `insights`, `brain` or `settings`) in the child template.
3. Render with `web._viewer_response`, passing `user`.
4. Build the page from the macros. Put what is left in the page's stylesheet under `@layer archie.pages`, linked from the `styles` block.
5. Drop the page's old stylesheet once nothing else uses it.
