# PerKan

A personal Kanban board with sprints. Flask, SQLite, one container. It has a web UI and an MCP server, so you and Claude work the same board.

## Run it

```bash
docker compose up --build -d      # http://localhost:5000 (set HOST_PORT to change)
```

Or without Docker: `pip install -r requirements.txt && python app.py`.

Data lives in `data/perkan.db`. To back it up, copy the whole `data` directory (the `-wal` and `-shm` files belong with it). The UI's Download/Import buttons also give a portable JSON backup. When an upgrade has to change the database's schema, Perkan first copies it to `data/perkan.db.before-v<old version>-<UTC time>` (never pruned; delete old ones when you no longer need them), and refuses to start if that copy fails.

Connect Claude Code: `claude mcp add --transport http perkan http://localhost:5000/mcp`

There is no authentication, so keep it on localhost or a trusted network. Requests with a foreign `Origin` header are rejected; `MCP_ALLOWED_ORIGINS` (comma-separated) allows others.

## Sprints

Columns are workflow status. A sprint is a time box that cards belong to, so there is one Done column. A card in no sprint is in the backlog. A few rules aren't obvious:

- **Only the active sprint's cards leave the first column.** A backlog card (or one in another sprint) stays in To Do until it joins the active sprint. Joining and moving in one update is fine.
- **Cards created past the first column join the active sprint.** Add a card straight to In Progress or Done and it lands in the sprint, flagged "added mid-sprint". Pass `sprint: "backlog"` to opt out. With no active sprint it stays in the backlog.
- **Every sprint has a start date, never after its end date.** Leave it out and it is today, or, while a sprint is active, the date that sprint ends (completing a sprint makes the next one the same way). A start date can't be cleared, and a request that would start after it ends is refused.
- **Sprints are never closed automatically.** One is active at a time; past its end date it shows "ended N days ago" until you complete it. Completing offers to carry unfinished cards to the next sprint, send them to the backlog, or leave them.
- **Done cards of a closed sprint are hidden** from the board and `list_cards`. `include_closed=true` or a `sprint` filter shows them.
- The board's **🏃 Current sprint** button hides everything outside the active sprint (your choice is remembered in the browser).
- **Meeting cards.** Set `meeting: true` on `create_card`/`update_card` (or tick "Is a meeting on the calendar" in the card editor) to mark a card that is itself a scheduled calendar meeting, one that can only be done at that time. A card that merely came out of a meeting (an action item) is not a meeting card. It gets a 📅 badge, the board has two toggle buttons, **📅** (meeting cards) and **☑** (regular cards); each shows or hides its type, both start on, both off shows no cards, the choice is remembered and combines with Current sprint, and `list_cards` takes `meeting=true|false`.
- **Tags.** A card can carry tags (`tags` on `create_card`/`update_card`, or the comma-separated Tags box in the card editor and on the card page). They are stored lower-case with repeats dropped (at most 20, 40 characters each); an update replaces the whole list, `[]` clears it. `list_cards` takes `tag=` to filter.
- **Estimates.** A card has an `original_estimate` and a `final_estimate`, both whole minutes (optional, never negative; `null` or `""` clears). The original locks for good once the card is in an active sprint (it is locked by starting the sprint or by adding the card to it, and stays locked after the card leaves or the sprint closes); changing it then returns 409, resending the same value is fine. The final estimate is editable any time and carries `estimate_source` (`human` by default, or `laya`). `estimate` is the working figure everywhere cards are returned: the final estimate, else the original. Cards already in a sprint when this was added are not locked.
- `PERKAN_TZ` (default UTC) decides which day counts as today. Put it in `.env` (for example `PERKAN_TZ=America/Chicago`); docker-compose passes it to the container only when it is set.
- **Burn-up** (`/burnup`, `GET /api/sprint/<id|active>/burnup?step=hour|day`) plots the cumulative minutes a sprint's cards spent in columns marked Counts as work, across the sprint's dates. It is wall-clock time, counted only while the card was in that sprint (card sprint history) and inside the sprint's dates; cards in progress together add up. The minutes are split by how the card came into the sprint: **planned** (in the sprint when it was started) or **added** after it started (the same rule as the board's added-mid-sprint badge). The chart stacks the two (added is the hatched band on top, with a ▲ where each card came in) and the totals always add up; every point and the response carry `planned_minutes` and `added_minutes`, and `additions` lists the added cards. A card with no recorded column history is listed as unknown, not as 0; a card in the sprint with no sprint history counts for the whole sprint and is flagged. `PERKAN_TZ` also sets where each day starts and the times shown. **Working time** (Settings > Working time, `GET/PUT /api/settings/calendar`, `POST /api/settings/holidays`, `DELETE /api/settings/holidays/<date>`): per-weekday on/off and hours, plus holidays (one `yyyy-mm-dd [label]` per line to import). The burn-up's Hide non-working time toggle (or `?hide_non_working=true|false`, default from the saved setting) leaves those days, and in the hourly view the hours outside working hours, off the x-axis. Time tracked in hidden stretches is not dropped: it lands in the next shown point, so totals are identical either way.

Moving from a weekly "Done m/d" column setup: `scripts/migrate_to_sprints.py` turns them into closed sprints (dry run unless `--apply`; back up first).

## Card order

Every card has one global `order` (unique, lowest first). Moving a card to another column keeps its `order`, so relative positions survive. `position` (index in the column, 0 = top) works on create and update and changes only that card's `order`. An explicit `order` wins over `position`.

## Dates and stats

Every column change is recorded (`GET /api/card/<id>/history`). From that, cards carry `created_at`, `started_at` (first move out of the starting column), `completed_at` (last entry into a done column; clears if the card leaves) and `column_since`.

**Back-dating.** `PUT /api/card/<id>` (a column move) and `POST /api/card` (a card created past the first column) take `started_ago_minutes` (or `at`, a UTC timestamp, not both) when you started before you touched the board. The history row gets that time and source `backdated`, so `work_minutes` and the burn-up count it. It is refused (400) when in the future, earlier than the card's previous column change, or on an update that does not change the column. The burn-up still counts only time while the card was in the sprint, so minutes before it joined are not added. MCP: `update_card` / `create_card`. On the board, a card in a column that counts as work has an ⏪ button in its footer (shown on hover): it asks how many minutes earlier the work really started and calls `POST /api/card/<id>/backdate` (MCP `backdate_card`, body `{minutes}`), which shifts the start of the card's current stay back (source `backdated`; 400 if that would pass its previous column change, 409 if it has no history row). If the card joined its sprint at or after that start (created or added for work already under way) the sprint join moves back by the same amount, so the minutes reach the burn-up; a card that was in the sprint before it started is left alone, and a card created with `started_ago_minutes` joins the sprint at the back-dated time. Moving a card never prompts. The New Task form has a "Started minutes ago" field when its Status is such a column.

**Scheduled close.** `PUT /api/card/<id>` takes `close_at` (a UTC timestamp) or `close_after_minutes` (a number above 0, counted from now), not both; null or an empty string cancels. When the time passes the card moves to the current done column and the history row is stamped at `close_at` (source `scheduled`), so a meeting or fixed-length task records exactly that worked time even if nobody moved it. There is no timer to lose: due closes are applied before any page or API request is served and by a 30-second tick in every worker, so a restart closes whatever came due meanwhile, and workers racing on one card write one history row. A time already past closes the card at once; it cannot be before the card's previous column change, and a card in a done column cannot be scheduled (400). A card in the first column needs the active sprint, as for a manual move (409; if that stops being true by the time it is due, the schedule is dropped with a note). Any manual column move cancels the schedule, unless the same request asks for a new one. The card carries `close_at` until it closes; the card page shows it with a Cancel link and a "Close after (minutes)" field. MCP: `update_card`.

**Card page and edit dialog.** The card page (`/card/<id>`) does everything the board's edit dialog does (Save, Split, Duplicate, Merge into…, Delete, Copy link) and also edits the column and sprint and shows the notes and history. The logic they share lives in `static/cardshared.js` (`PerkanCard`): the PUT body from the form values (only changed estimates are sent, so a locked original is never touched), the estimate and close hints, copy link, delete, duplicate and the Split dialog. The two pages still build their own forms, so a new field needs its input added to both, but its rules go in `PerkanCard` once. The Split dialog's project field is a plain type-ahead list on both pages.

The ⏱ on a card is its total time worked: `work_minutes` on every board card, the wall-clock time spent in columns marked Counts as work (the open stretch counts up to now). The server computes it so auto-refresh repaints it as it grows; cards with no recorded column history show no ⏱. Time in the current column is in the card's history (`column_since`).

`GET /api/stats` (MCP: `get_card_stats`) turns these into durations in days (backlog, work, lead, time in current column) with summaries overall and per project and sprint. Filters: `project`, `sprint`, `created_since`, `completed_since`.

A column counts as done when `is_done` is set on it. `column: "done"` in `create_card` / `update_card` means the one marked `is_current_done`.

## API and MCP

Every MCP tool calls the matching `/api/*` route, so behavior is the same as the UI. The tool descriptions list the arguments. Things worth knowing:

- Hidden columns (and their cards) are left out of `GET /api/board`, `/api/columns` and `/api/cards` unless `?include_hidden=true`. Export always includes everything.
- `GET /api/cards` returns `{cards, total}`; filters are `column`, `project`, `assignee`, `sprint`, `query`, paged with `limit` and `offset`.
- Projects can carry `repo_path`, `repo_url`, `notes` and `links` (Settings > Projects, pencil icon; `/api/project`, MCP `create_project` / `update_project`). They are shown only when set. On update, a field you leave out is unchanged and an empty value clears it; `links` replaces the whole list. Merge-importing never blanks a project's fields. Projects have no order of their own: they are listed alphabetically, and `/api/project/<n>` counts in that order.
- `GET /api/card/<id>/history` (MCP `get_card_history`) also returns `time_in_columns`: wall-clock minutes the card spent in each column it has been in, repeated stays summed and the current column counted up to now (the card edit modal shows it). Cards with no recorded column history report `known: false`, not zeros.
- **Estimate error** is worked minutes divided by the estimate (1 = on target, above 1 it took longer). It is shown for the original and the final estimate on the card page, in the project summary table (with a project line of totals) and in `GET /api/stats` / `get_card_stats` (`estimate_error` overall and per project). Only cards that have the estimate and some worked time count; unestimated cards are left out, never counted as zero.
- `POST /api/card/<id>/notes` (MCP `add_card_note`, body `{text}`) appends a timestamped progress note without touching the description and returns just the note. Notes are listed under `notes` in `GET /api/card/<id>/history` and shown in the card edit modal and on the card page. `PUT /api/card/<id>/notes/<note id>` (MCP `update_card_note`, body `{text}`) replaces a note's text, keeping its id, time and source and setting `edited_at`; `DELETE` on the same URL (MCP `delete_card_note`) removes the note completely, with no audit entry.
- `POST /api/merge-cards` (MCP `merge_cards`, body `{source, target, confirm}`; card page: Merge into…) merges the source card into the target and deletes the source. Both cards must be in the same column (409 otherwise): there is no sensible choice of column for the merged card, so move one first. Without `confirm: true` nothing changes and the answer is a preview. The target keeps its own title, project, column, sprint and estimates (the source's estimates go into a note) and gains the source's description (under a `Merged from` separator), notes (original times), links (duplicate URLs dropped), tags (max 20) and its column and sprint moves with original timestamps. Those moves are listed as `merged_activity` in the history, apart from the target's own moves, so its dates and time per column do not change. All or nothing; there is no undo.
- Columns can be **stacked** (`stacked`): visible stacked columns that sit next to each other share one slot on the board and split its height equally, but only when they have the same **stack group** (`stack_group`, default 1); use different numbers for two separate stacks side by side. They can also be marked **Counts as work** (`counts_as_work`), which is what the burn-up counts as time spent. Both are in Settings > Statuses, `create_column` / `update_column` and export/import.

## Tests

`python -m unittest discover -s tests -v` (needs Flask; uses a temporary data directory).
