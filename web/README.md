# web/: the new site (FastAPI + Jinja + HTMX)

The replacement for the Streamlit app. Plan, phases and the page-by-page parity table:
[`docs/web-rewrite.md`](../docs/web-rewrite.md). Kickoff prompt for a Claude session:
[`docs/web-rewrite-prompt.md`](../docs/web-rewrite-prompt.md). Hosting: [`DEPLOY.md`](DEPLOY.md).

It imports `ais_fmd` (domain, config, data) from the repository root, so the money rules have one copy that
both apps use.

## Run it

From the repository root:

```bash
python3 -m venv .venv && .venv/bin/pip install -r web/requirements-dev.txt
.venv/bin/uvicorn app:app --app-dir web --port 8000 --reload --reload-dir web
```

Then open http://localhost:8000. To put a page next to its Streamlit original on the same sample data, also
`pip install -r requirements.txt` and run:

```bash
AIS_FMD_SANDBOX_DB=web/.sandbox/dev.db .venv/bin/python -m streamlit run app.py
```

## Test it

```bash
.venv/bin/python -m pytest web/tests
```

The tests use sample data in a temporary file and never read `web/.env`. CI runs them in their own job
(`web` in `.github/workflows/tests.yml`), without Streamlit installed, as the site is deployed.

## Data

- With no `web/.env`, it uses sample data in `web/.sandbox/dev.db`, created on first run. The site is open, and
  the profile menu (top right) switches between the President, the Treasurer and each VP.
- To read FMD Staging, copy `.env.example` to `web/.env` and paste the staging secret key (Mason does this).
  The site then asks for sign-in: set `TREASURY_PASSWORD` and `WEB_SESSION_SECRET` in the same file.
- `data.py` refuses any other Supabase project, so a live key can never reach this site before cutover.

## Who can open what

- `nav.py` lists every page, its address and its minimum role, in the same shape as `PAGES` in the root
  `app.py`. The shared `ais_fmd.nav.visible_pages` decides what each person sees.
- Every route is gated by `identity.page(...)` or `identity.tab(...)`, which ask that same function. A page
  outside someone's navigation answers 403, whatever address is typed.
- A VP is limited to their own committee by `identity.lines_for`, on the server.

## What exists so far

| Path | What |
|---|---|
| `app.py` | The app: session cookie, routers, the sign-in and refusal handlers |
| `boot.py` | Import path, `web/.env`, and the Streamlit stand-in. Imported first by everything |
| `streamlit_standin.py` | What `import streamlit` means here (session, the two caches, the theme), so shared modules load unchanged |
| `identity.py` | The session, Google and password sign-in, the role and committee gates |
| `nav.py` | Pages, hub tabs, routes, and which have been moved (`built`) |
| `render.py` | Templates and what every page is handed |
| `data.py` | Reads through `ais_fmd`, with the guard against the live database |
| `routes/` | One module per page. `pending.py` stood in for pages not moved yet; every page is moved now and it serves nothing |
| `tables.py`, `templates/_tablekit.html` | Tables sorted on the server, the order held in the address |
| `charts.py`, `static/charts.js` | Charts: the shared Plotly figures in this site's ink and type, drawn for light and dark, shown by plotly.js |
| `routes/assistant.py`, `static/assistant.js` | Assistant: a question in the address, answered by `ais_fmd.domain.assistant` (which also decides who may be told what); the answer's table, chart and the page to check it on; answers stack as a conversation when scripts are on |
| `static/fmd.css`, `../DESIGN.md` | The site's one stylesheet and the rules behind it: Glass, chosen in phase 7. Panes are solid where the device asks for less transparency; Transparency in the profile menu (`POST /profile/transparency`, cookie `fmd_glass`) is that browser's own answer |
| `routes/help.py` | Assistant > Help: the runbook, with its live figures and one section per address |
| `routes/audit.py` | Settings > Audit Log: who changed what, filtered, sorted and paged on the server |
| `routes/reconciliation.py` | Reconciliation: the ledger against the statement balances, and recording a statement period |
| `routes/my_transactions.py` | A VP's My Transactions: their own committee's ledger (filtered, sorted and paged on the server), its CSV, and flagging a charge for the treasurer. Only a VP opens it, and only their own committee's rows are ever read |
| `routes/event_calendar.py`, `clubevents.py` | Events > Calendar: the club's events by month or as a table, one event's panel, linking purchases to events (the treasurer only), and syncing a schedule workbook or calendar file. Everyone opens it; a VP sees money for their own committee only |
| `gators.py` | The Gators' games on the plan's calendar, from the public calendar on floridagators.com, with the site's own lists behind it. Sample mode and tests never go to the internet; to see real games in the sample, save that calendar as `web/.sandbox/gators.ics` |
| `schedulebook.py` | `/events/schedule.xlsx`: every event as a spreadsheet laid out like the club's event schedule |
| `planpace.py` | The dashed line on Home's and My Committee's pace charts: where the term ends if the planned events cost what the plans say |
| `routes/event_pair.py`, `pairing.py`, `timing.py`, `static/pairing.js` | Events > Charges > Pair one at a time (the treasurer): one charge, the events it can have paid for, and the rule for which days those are |
| `routes/attendance.py`, `attendance.py`, `static/attendance.js` | Events > Attendance: how many came to each event held, counted or typed on a phone; a VP's own committee's, the treasurer's all of them |
| `projected.py` | What each committee put down as an event's cost (`planned_events`), shown beside the event on Events > Calendar: a VP's own, the treasurer's and president's all of them, a member none |
| `routes/event_charges.py`, `chargemap.py`, `static/chargemap.js` | Events > Charges: a month of charges beside the events they paid for, a line from each to its event; a charge's panel; confirm (one, a week's strong matches, or the strong and probable ones at once), link and move (the panel, or a drag), a VP's "Not this event", the treasurer's unlink, and one undo. `look=table` gives the treasurer the month's unsettled charges as one table to link together. Officers and up open it; a VP sees and changes their own committee's charges only; the President changes nothing |
| `routes/event_plan.py`, `eventplan.py`, `static/eventplan.js` | Events > Plan: a committee's next semester, suggested from what it held before (`ais_fmd.domain.event_recommender`); the calendar with planned events and, when asked for, dashed suggestions; the searchable suggestions list; as a month, the whole semester or one week (`span=` in the address; a drag crosses months), the one saved plan as a table, the editor, add / skip / move / undo, the budget share, and the treasurer's game schedule. A VP plans their own committee; the treasurer any; the President looks |
| `routes/planner.py` | Planner: next term modelled on a past term's actuals (`ais_fmd.domain.scenarios`). A calculator: it writes nothing and the scenario lives in the address. Treasurer and President |
| `plansheet.py`, `static/plansheet.js`, `plancharts.py` | The plan as a spreadsheet (Events > Plan, `as=sheet`; saved whole or not at all, and two people's changes are merged) and the two charts under either view |
| `routes/my_plan.py` | My Plan's old address: it goes to the plan as a spreadsheet |
| `freshterm.py` | Which semester a VP's pages open on between terms |
| `statements.py` | How far the treasurer's uploads reach: a past planned event counts as planned until one is made after it |
| `version.py` | The note at the bottom of every signed-in page: the last updates by pull request number, newest first. Add one with each pull request people will notice |
| `routes/treasury.py`, `treasury.py` | Treasury: a term's budget allocations; the terms and each one's settings (dues rates, price dates, sponsorship goal, closed or open), the sponsorship history and who each payment was from, adding a term; and the six CSV exports |
| `routes/access.py`, `access.py` | Settings > Officer Access: who signs in with Google and as what (add, change, remove), beside the officer mailboxes written into the app. `identity.listed_now` is what makes a change reach someone already signed in |
| `routes/roster.py`, `membership.py` | Dues > Roster: read a membership sheet, save it as a semester's roster, the six lists that set it beside the dues payments, confirming a near-miss name, the two CSV downloads |
| `routes/importer.py`, `upload.py` | Import & review: read a bank export, sort it by the rules, one optional Haiku run, review, save. The statement rides in the page, signed, between requests |
| `routes/review.py`, `attention.py`, `disputes.py`, `aicheck.py` | Needs attention: the uncategorized rows with the categorizer's suggestions and booking them; the VPs' flags and the treasurer's verdict on each; the AI check's run and its flags |
| `routes/alerts.py`, `routes/quality.py` | Alerts & Reports with the board pack file, and Data Quality with its drill-down rows |
| `routes/committee.py`, `templates/committee.html` | My Committee and its printable report. `_scope` decides whose committee a request is about |
| `templates/`, `static/` | Pages, the partials HTMX swaps in, the stylesheet, HTMX itself (2.0.4) |
| `build.py`, `vercel.json` | The host's build step and settings (see `DEPLOY.md`) |
| `tests/` | Test-client tests: navigation, every route per role, sign-in, the guards |
