# Google plugin

Gives the agent the signed-in user's Google Workspace: Gmail search, read and label/archive
changes, Calendar reads, Drive search and reads, Meet notes/transcripts/recordings, and a
cross-service search. It calls the Gmail, Calendar v3, Drive v3, Sheets v4 and Meet v2 REST
APIs with `httpx` and one OAuth token.

## Namespaces and functions

Six namespaces, all documented for the model in `skills/google/SKILL.md`:

- `google`: `google.search` (metadata-only search across mail, calendar and drive).
- `mail`: read `mail.search`, `mail.read`, `mail.list_labels`, `mail.download_attachment`; write `mail.label`,
  `mail.archive`, `mail.unarchive`, `mail.mark_read`, `mail.mark_unread`, `mail.star`,
  `mail.unstar`.
- `calendar`: read `calendar.today`, `calendar.upcoming`, `calendar.event`,
  `calendar.search`.
- `drive`: read `drive.search`, `drive.list`, `drive.metadata`, `drive.read`, `drive.export`,
  `drive.comments`.
- `sheets`: read `sheets.tabs`, `sheets.read`, `sheets.download`, `sheets.inspect`.
- `meet`: read `meet.notes`, `meet.transcript`, `meet.recording`.

Write = gated by `policy.write`; everything else by `policy.read`.

## Credential

One OAuth credential covers all six namespaces. `archie auth login google` runs the browser
flow through the orchestrator with fixed Google endpoints, `access_type=offline` and
`prompt=consent`, requesting the read-only Gmail, Calendar, Drive and Meet scopes plus
`gmail.modify` and `userinfo.email`. Google has no dynamic client registration, so an
admin must set the Google OAuth client (client ID and optional secret) on the credentials
page before login can start, and the redirect URI
`<orchestrator public_url>/auth/callback/google` must be registered on the Google OAuth
client. The client lives encrypted in `oauth_clients`, is sent on the token exchange and
refresh, and its secret is never returned by the auth API. The orchestrator refreshes the token before it expires. Not
projected into the container environment.

Sheets needs no extra scope: the Sheets API accepts `drive.readonly` for reads. It does need
the **Google Sheets API** enabled on the GCP project that owns the OAuth client (APIs &
Services → Library). Without it every `sheets.*` call fails with a `GoogleAuthorizationError`
carrying Google's `SERVICE_DISABLED` message.

## Configuration

Set on the plugin's page in Settings; the keys below are the `plugin:google` config
document (see [docs/config.md](../../docs/config.md#plugins)).

```yaml
enabled: true
settings:
  timezone: Europe/London   # default
policy:
  read: {enabled: true}     # default
  write: {enabled: true}    # default false; needed for mail label/archive/read/star changes
```

| Key | Type | Default | Read | Meaning |
| --- | --- | --- | --- | --- |
| `auth.client_id` | str | none | startup (orchestrator) | Google OAuth client ID |
| `settings.timezone` | str | `Europe/London` | startup | IANA zone for the day boundaries of `calendar.today` and `calendar.upcoming`; an unknown zone falls back to the default |
| `policy.read.enabled` | bool | `true` | every exec call | All read functions |
| `policy.write.enabled` | bool | `false` | every exec call | Mail mutations |

No scope: a non-empty `scope` in either block is a config load error. `enabled: false`
removes all six namespaces and the skill.

## How it works

- `common.py`: typed `GoogleError`s, input validation, `require_read()` / `require_write()`,
  `credential()` (token from `context()`) and the shared `google_json()` / `google_text()` /
  `google_bytes()` HTTP helpers, which never follow redirects and sanitise provider errors.
- `discovery.py` (`google`), `mail.py`, `calendar.py`, `drive.py`, `sheets.py`, `meet.py`: one
  module per namespace. `__init__.py` imports them relatively so `calendar` and `mail` never resolve to
  the stdlib modules.

Label cache: `mail.label` resolves USER label names to IDs through `mail.list_labels`'s data,
cached in the plugin cache under `google.labels` for 24 h (default `cache.max_bytes`, 256 KiB).
A warm cache lets `mail.label` run with reads disabled; a miss or malformed entry needs read
policy. System labels (INBOX, UNREAD, STARRED) can only be changed through the dedicated
functions. Mail mutations take 1-500 message IDs per call. `mail.download_attachment` writes
one Gmail attachment under an existing active-workspace directory, using the provider filename
or an explicitly supplied safe basename, and refuses files over 10 MiB or existing destinations.

Drive: every `files.get` and `files.list` call, including `google.search`'s Drive source, sends `supportsAllDrives=true`, and lists add
`includeItemsFromAllDrives=true` and `corpora=allDrives`, so shared-drive files are found and
read (`files.export` and `comments.list` have no such parameter). `drive.read` exports native
Docs/Slides/Sheets and returns textual files inline. With `format="auto"` it downloads any
other non-native file into a new `tempfile.mkdtemp(prefix="archie-drive-")` directory (file
mode `0600`, 50 MiB cap checked against metadata `size` and while streaming, 120 s httpx
timeout) and returns the path and MIME type. The on-disk name is the Drive name reduced to
`[A-Za-z0-9._-]`, because the model passes the path to shell commands. Meet's private `read_reference` calls never download.
`download_name` / `write_download` live in `common.py`.
`drive.export` converts a native Doc, Sheet or Slides deck through `files.export` to one of a
fixed set of formats per type (Sheet: xlsx, ods, pdf; Doc: docx, odt, pdf, md, txt; Slides:
pptx, odp, pdf, txt) and writes it like a download (50 MiB, 120 s). Drive's own export limit
is about 10 MB.
`drive.comments` pages `comments.list` (up to 100 per page, 5 pages) and projects comments,
replies, mentions and assignees.

Sheets: `sheets.py` routes every Sheets API v4 call through `sheets_request`. `sheets.tabs`
makes one `spreadsheets.get` call with a `fields` mask that has no cell data. `sheets.read`
first fetches a light outline (titles, ids, grid sizes) to resolve the tab, then one
`values.get` call on a bounded A1 rectangle. It requests at most 200,000 grid cells, returns
at most 50,000 cells cut at whole rows, and caps the response at 20 MiB. Truncation is
decided by whether the request reached the rectangle's last row, because the API drops
trailing empty rows; `next_range` continues with the same columns.
`drive.read` on a Sheet still returns Drive's first-tab CSV, and adds `tabs` (titles from
one outline call through the private `sheets.tab_titles`) and `handoff: "sheets.tabs"`; a
failed tab lookup leaves `tabs: null` and keeps the CSV. `google.search` hands Sheets off to
`sheets.tabs` instead of `drive.metadata`.
`sheets.download` reads the whole rectangle in one `values.get` call (50 MiB, 120 s, no
cell cap) and writes CSV through `common.write_download`, the same private temp-file writer
Drive downloads use. `sheets.inspect` makes one `spreadsheets.get` call with `ranges` and a
grid-data `fields` mask (entered values, notes, validation, number formats) on a window of at
most 200 rows and 10,000 cells (10 MiB response cap), and projects formulas and notes per
cell, validation rules and number formats grouped, and the tab's structure objects that
intersect the window.

No startup hook.

## Tests

`plugins/google/tests/`: `google_fakes.py` holds `fake_credential`, `google_context` and the
fixtures `google_context_installed` (autouse), `policy` and `google_settings`; `conftest.py`
imports them. Run `uv run pytest -q plugins/google`.

See [docs/plugins.md](../../docs/plugins.md) for the manifest format, the plugin SDK and testing conventions.
