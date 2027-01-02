# The web rewrite: moving off Streamlit

Status: started 2026-12-10, set-up decisions made 2026-12-21. Owner: Mason (treasurer). The work is done by Claude.

## Decision

- **Production today:** aisfmd.streamlit.app (Streamlit, branch `main`, live Supabase). It keeps running and
  keeps getting fixes until the new site has replaced it.
- **Backup:** the old Streamlit app on `sandbox/mvp-rebuild`. It is temporary, and Mason retires it.
- **The new site:** FastAPI + Jinja templates + HTMX, in `web/` in **this repository**. When it matches the
  Streamlit app page for page and Mason has checked it, it becomes production and the Streamlit app is retired.

Why FastAPI + HTMX (the prototypes on `claude/frontend-prototypes` compared it with Next.js + React):

- One language. The 17k lines of `ais_fmd/domain`, the data layer and the 73 test files are Python, and the new
  site calls them directly. A React front end would need a second language, an API layer and a JSON contract
  between them.
- The current pages are "the server draws HTML, a little JavaScript wires it up", which is what HTMX does. The
  planner calendar is the hardest page, and it took about 40 lines of plain JavaScript.
- Fewer moving parts to break while nobody is watching it (no Node build, no bundler, no framework upgrades).
- If one page ever needs heavy client-side state, that page can mount a small React or vanilla-JS island
  without changing the rest.

Why the same repository and not a new one or a fork:

- `ais_fmd/domain` decides where money is booked. It has one copy, it is tested, and both apps use it. A second
  repository would fork it, and every categorization fix would have to be made twice.
- The migrations, `scripts/prod/supabase_push.py`, the rules in `CLAUDE.md` and the CI all apply unchanged.
- At cutover, nothing moves: the Streamlit files are deleted and `web/` is what is deployed.

## What can be reused, measured on `staging` on 2026-12-10

| Package | Python files | Uses Streamlit | In the new site |
|---|---|---|---|
| `ais_fmd/domain` (17.3k lines) | 51 | 0 | Use as is |
| `ais_fmd/config` | 3 | 0 | Use as is |
| `ais_fmd/data` (6.4k lines) | 7 | 2 | Use; replace the `st.cache_*` in `repositories.py` |
| `ais_fmd/settings.py` | | lazy `st.secrets` | Use; read environment variables (it already prefers them) |
| `ais_fmd/auth.py` | | `st.session_state`, `st.login`, `st.user` | Keep the pure half (`_identity_for_google_user`, roles, scope); replace the session and sign-in half |
| `ais_fmd/ui` (5.6k lines) | 18 | 12 | Rewrite as templates. `build_markup`-style pure functions can be lifted. `theme.py` holds the design tokens |
| `ais_fmd/views` (8.8k lines) | 30 | 23 | Rewrite as routes + templates, one page at a time |

## Branches and environments

- `web` is the long-lived branch for the rewrite, cut from `staging`. Work lands on `web` through PRs. Merge
  `staging` into `web` often, so fixes to the domain code reach the new site.
- Prefer adapters in `web/` over edits to `ais_fmd/` (shared code). When a shared change can't be avoided, keep
  it backward-compatible and open it as its own PR into `staging`, because it also changes the live Streamlit
  app. Carry the same commit on `web` so the rewrite isn't blocked, and list it for Mason. `web/` changes never
  affect the Streamlit app.
- The new site uses **FMD Staging** (`fwvrnluxkechvhitsgyu`) until cutover, never live: it reads it from phase 0
  and writes to it from phase 2. The guard in `web/data.py` refuses any other Supabase project. Mason pastes the
  staging key into `web/.env` (and into the host) himself. With no key, the site falls back to sample data.
- **Hosting: Vercel**, the free Hobby plan, in an account Mason creates with the treasury Google account
  (decided 2026-12-21). Branch previews read FMD Staging. The production environment gets no database secrets
  until cutover. Phase 0 confirms on Vercel's site that the current Python limits still fit, and writes
  `web/DEPLOY.md`: the settings and the names of the secrets Mason pastes, never their values.
  Checked 2026-12-21: the limits fit, but Hobby cannot connect a repository owned by a GitHub organization,
  which this one is. So previews are deployed from GitHub Actions (`.github/workflows/web-preview.yml`, off
  until Mason sets it up); `web/DEPLOY.md` has the steps and the alternatives.
- The new site runs without Streamlit installed. `ais_fmd/auth.py` and `ais_fmd/data/repositories.py` import
  it at the top, so `web/streamlit_standin.py` stands in for that import and both are used unchanged.

## How the work is run (decided 2026-12-21)

- Claude keeps going phase after phase without waiting for a review. One PR per phase into `web` (per page for
  the big pages). When CI is green, Claude squash-merges it into `web` itself and starts the next one.
- Claude never merges into `staging` or `main`, and never opens a PR into `main`.
- Mason looks at the running preview whenever he likes. What he asks for goes to the top of the list.
- The parity table below is the running record. Every PR updates it.

## Phases

0. **Foundation.** `web/` app skeleton, layout and navigation, design tokens from `ais_fmd/ui/theme.py`, a
   request-scoped identity and role gate, Google sign-in plus the shared treasury password (the same two paths
   as `auth.login_gate`), the staging guard, FastAPI test-client tests running in CI, and the Vercel preview.
1. **Read-only pages:** Home, Dues, Transactions (list), My Committee, Reports, Alerts & Data Quality,
   Reconciliation, Audit log, Runbook.
2. **Pages that write:** the Transactions review and confirm flow, Review Queue, Import Statement, Dues checks,
   Roster, Officer Access, Settings, Treasury, My Plan, Planner.
3. **Events hub:** Calendar, Plan (the prototype's planner is the starting point), Charges (the charge map).
4. **Assistant.** The model stays off on staging (`AIS_FMD_LLM_ENABLED=0`); test with a fake.
5. **Parity check:** every row of the parity table, every role, against the Streamlit app on the same data.
6. **A richer semester planner:** a whole-semester view and a week view next to the month, dragging across
   months, and one saved plan per committee that the VP and the treasurer both see and edit.
7. **A fresh visual design:** two or three directions, each shown on the same real pages (Home, Transactions,
   Plan) for Mason to choose from. Nothing is restyled until he picks one.
8. **Cutover** (checklist below).

Built into every page from the start, because they cost nothing extra here:

- **Real tables:** server-side sort and filter, wrapped text, sticky headers, links in cells, totals rows.
- **Phone layouts:** every page usable at 390px wide; wide tables become stacked rows.
- URLs that hold filters, tabs and months. Keyboard access and visible focus.

A page is done when it does everything its Streamlit page does, for every role (Member, Officer/VP, President,
Treasurer), with tests. Mason's look comes when he has time; it doesn't hold up the next page.

## Rules that do not change

Everything in `CLAUDE.md` applies. In particular:

- The new site never writes to live before cutover, and stored categorizations on live
  (`transactions.budget_category`, `purpose`) are never overwritten.
- Backend schema changes go to live only through `scripts/prod/supabase_push.py`, with Mason's yes for that push.
- Never handle the database password or the service keys. Mason pastes secrets into the host himself.
- A VP sees only their own committee. Scope is enforced on the server (`auth` + the backend's
  `allowed_committee_ids`), never by hiding a control.

## Cutover checklist

Mason gave the go-ahead on 2026-12-23: cut over during the winter break so the new VPs plan Spring 2027 on the
new site. He set the shape (one production site on live at `aisfmd.vercel.app`, one staging site for practice,
`web` renamed `staging`, the Streamlit staging app retired, Streamlit live kept for a few weeks). The steps, in
order and with every setting, are in `web/DEPLOY.md` under "Going to production".

- [x] The guard in `web/data.py` lets the production deployment, and nothing else, read live. Done 2026-12-23
      in its own PR: live needs Vercel's own `VERCEL_ENV=production` and `AIS_FMD_DATA=live` together, and a
      preview or a laptop holding a live URL is still refused.
- [x] The production deploy exists (`.github/workflows/web-production.yml`), off until `VERCEL_PRODUCTION` is `on`.
- [x] A backup of live, and `budget_buffers` pushed to it. Done 2026-12-23 by Mason; `confirm-safe` run.
- [ ] The 2026-12-22 corrections made on FMD Staging are repeated on live, before staging is re-copied.
- [ ] Production variables on the host, pointing at live. A Google OAuth client of its own for the
      new address, in the FMD1 project. The new VPs on live's officer list.
- [ ] `staging` renamed `streamlit-staging`, `web` renamed `staging`, PR #30 closed, the Streamlit staging app
      deleted. A PR from `staging` to `main`, merged by Mason, makes the first production deploy.
- [ ] On production: the Spring 2027 term added and the events calendar synced. Live has neither.
- [ ] The production site's figures compared with the Streamlit app's on the same live data, before a VP is
      sent the link.
- [ ] FMD Staging re-copied from live and scrambled (names, payment details, amounts by a steady percentage).
      Written 2026-12-23 (`scripts/prod/scramble_staging.py`, part of `seed-staging`), not run on staging yet.
- [ ] The full test suite passes, old and new.
- [ ] Switch the link the officers use. Keep aisfmd.streamlit.app running for a few weeks.
- [ ] Retire the Streamlit app and delete `app.py`, `ais_fmd/views`, `ais_fmd/ui` and `.streamlit/`.
      First move `ais_fmd/ui/charts.py` and `ais_fmd/ui/theme.py` into `web/`: the new site draws its charts
      with them.
- [ ] `CLAUDE.md`: the section on the web rewrite still says the new site never reads live. Mason changes it.

Dropped by Mason's decision on 2026-12-23: "every page checked by Mason" and "a week of the treasurer and two
VPs on FMD Staging" as gates. The club is paused for the break, and the Streamlit app stays up as the fallback.

## Where it stands

| Phase | State |
|---|---|
| 0. Foundation | Done 2026-12-21, except the Vercel preview, which waits for Mason's account (`web/DEPLOY.md`) |
| 1. Read-only pages | Done 2026-12-21: Home, Dues, the Transactions list, My Committee, Alerts & Data Quality, Reconciliation (reading), the Audit Log and Help (the runbook). Every part of those pages that writes is phase 2 |
| 2. Pages that write | Started 2026-12-21. Done: recording a statement period (Reconciliation), which set the pattern below; saving on the Transactions list; all of Needs attention (booking rows that have no committee; the treasurer's verdict on a VP's flag; the AI check's run and its flags); Import & review (a statement from the file to the books); Roster (the membership list, who has not paid, confirming a near-miss name). The Dues page itself writes nothing: its price dates are set on Treasury and move with it; Officer Access (who signs in with Google, and as what); all of Treasury (Budgets, Terms, Export); a VP's My Transactions (their committee's ledger, its download, and flagging a charge as not theirs); a VP's My Plan (the category plan for this semester and next, filling it in from past spending, and the budget request); Planner (the scenario calculator, which writes nothing). **Every page in phases 1 and 2 is moved.** Left in phase 2: nothing. Next: phase 3, the Events hub |
| 3. Events hub | Started 2026-12-22. Done: Calendar (the month and list views, an event's panel, linking purchases to events, syncing a schedule file) Charges (the month's charge map, the review that asks one question per charge, confirm, link and move, "Not this event", "No event needed", an event's possible charges, unlink, undo) and Plan (a committee's next semester suggested from its past ones: the month, the plan, the editor, add, skip, move, undo, the budget share, the game schedule). **Every page in phase 3 is moved.** |
| 4. Assistant | Done 2026-12-22: the question box, the examples for each role, answers with the tool that gave them and the page to check them on, their tables and charts, the conversation, and the explainer. **Every page of the Streamlit app now has its own page here**; `routes/pending.py` serves nothing. Next: phase 5, the parity check |
| 5. Parity check | Done 2026-12-22 on the sample data; what was compared, and how, is under "The parity check" below the parity table. Two things changed on the new site because of it (the Transactions list's opening term; sorting on a phone). Still open, and not something a sweep on sample data can close: a real Member in the browser, FMD Staging, and Mason's own look at each page |
| 6. Richer planner | Done 2026-12-22: Events > Plan shows a month, the whole semester or one week (`span=` in the address); a drag crosses months in the semester view, and from a month onto the neighbouring month's days shown beside it; the page says the plan is the committee's one saved plan and who last changed it. See "Events > Plan: the semester and the week" |
| 7. Fresh design | **Done** (2026-12-22). Mason chose **Glass** from four directions tried on the real pages. It is now the site's one stylesheet (`web/static/fmd.css`), with the rules for later pages in `DESIGN.md` at the top of the repository; the preview page, its bar and the other three directions are deleted. What it is, what was checked and what was not: "The design" below the parity table |
| 8. Cutover | Started 2026-12-23 on Mason's go-ahead. Done: the guard that lets only the production deployment read live, the production deploy workflow, and the steps for Mason (`web/DEPLOY.md`, "Going to production"). Nothing has touched live yet: the backup, the push, the production variables and the branch rename are Mason's, in that order |

Shared code (`ais_fmd/`) changed for the rewrite, for Mason to carry to `staging`:

- **The hidden buffer's storage (2026-12-22).** A new table, `budget_buffers`, with
  `fetch_budget_buffers` / `save_budget_buffers` on both backends and `load_budget_buffers` /
  `save_budget_buffers` in `repositories.py`, plus `supabase/migrations/20261222180000_budget_buffers.sql`
  and `tests/test_budget_buffers.py`. Only additions: no existing table, function or page changes, and
  the Streamlit app never calls any of it. It is its own PR into `staging`; the same commit is on `web`.
  The migration is not run anywhere yet. On live it goes through `scripts/prod/supabase_push.py push`
  on Mason's yes; FMD Staging gets the table from a re-seed after that, or from Mason running the same
  file there.

Noticed in shared code while porting, left alone because it also runs the live app. Each is a small `staging`
PR if Mason wants it:

- **An unlink reason past 200 characters is cut without saying so.** The Charges dialog's "Reason (optional)" box
  allows 300 (`ais_fmd/views/EventCharges.py`); `unlink_transaction_from_event` keeps the first 200 in the audit
  row. The new page stops at 200 and says so.
- The Charges by-committee table shows $126 for $126.89 (the grid's `$%d` cuts the cents) under a strip that
  rounds the same money to $127.
- The board pack's summary says "1 item need attention" (`ais_fmd/domain/report.py`; should read "needs").
- **The Roster upload on the live app stores what pandas guesses** (`ais_fmd/views/Roster.py` reads the sheet
  with default types; `ais_fmd/domain/roster.py` then turns each value into text). A blank row in a sheet with
  first and last name columns becomes a member named "nan nan", who counts as unpaid and lowers the collection
  rate. A UFID column with any empty cell is stored as "1123456.0", and an empty email as "nan". Reading the
  sheet with `dtype=str, keep_default_na=False` in the view fixes all three, as the new site does. Worth
  checking the live Fall 2026 roster for a "nan nan".
- Granting, changing or removing access writes no audit entry, on either backend, though `upsert_profile`'s
  docstring calls it "audited". Who was given Treasurer, by whom and when, is kept only as `created_by` on the
  row, with no date and no history. An audit entry there would be a `staging` change.
- In Streamlit the President cannot reach the Audit Log through Settings: the hub opens on Officer Access,
  which refuses the President before it draws the heading that holds the switcher.
- **In Streamlit's Treasury > Terms, the dues rates form and the sponsorship goal form show the newest term's
  values whichever term is picked**, because the picker sits inside the form and Streamlit does not rerun
  until Save (`ais_fmd/views/Treasury.py`; the price dates form already has its picker outside, with a comment
  saying why). Tried on the sample data: with a newest term that has no rates, picking Fall 2026 left the box
  empty and "Confirmed" unticked, and Save would have stored Fall 2026 with no rates, unconfirmed. On the goal
  form the same thing clears or overwrites an older term's goal. Until it is fixed: for any term but the
  newest, retype the values before saving. The fix is to move both pickers out of their forms.
- A term added with the wrong dates or name cannot be corrected in either app: there is no edit or delete, and
  nothing stops two terms' dates overlapping (`insert_term`). The new site refuses an overlap up front.
- "Reset & reseed data" (`SqliteBackend.reset`) leaves eight tables alone, among them `members`, `events`,
  `profiles` and `labeled_examples`, so a sandbox roster or an officer added in the sandbox survives a reseed.
- The Import page offers `.xls` files, but the reader for that format (`xlrd`) is in no requirements file, so an
  `.xls` export fails with "Could not read the file" on both sites. `.csv` and `.xlsx` work. Either add `xlrd`
  or stop offering `.xls`.
- In Streamlit, an AI check flag that has no draft for a VP shows "Draft to the VP" followed by "nan" whenever
  another open flag does have a draft (`ais_fmd/ui/spend_review.py`, `_open_flags`: the empty value arrives as
  NaN, which is truthy). The new site shows the line meant for that case.
- The Streamlit Review Queue books a suggestion on a retired budget line two ways. The single button goes through
  the committee's name, so "Operations" for a charge scored as Meeting Food is stored as Operations with no
  purpose and logged as overriding the suggestion. "Book all N as" passes the line itself, so the same choice is
  stored as Operations with purpose Meeting Food, which is also what an import stores. The new site does the
  second everywhere (see "Needs attention" below). `ais_fmd/views/ReviewQueue.py`, `_choose` against
  `_choose_many`.
- **A VP's budget request reaches nobody.** My Plan says "Budget request for Spring 2027 sent to the
  treasurer", and the request is stored (`budget_requests`) with an audit entry, but no treasurer
  page in either app reads it: `load_budget_requests` is called only by My Plan itself. Today the treasurer
  would find one only by reading the Audit Log, which holds the committee, the semester and the amount, and
  not the reason. The same is true of a VP's category plan. Showing each committee's request beside its box on
  Treasury > Budgets would close it, and is a `web/` change with no shared code; it is left for Mason to
  decide. (Phase 6's shared plan is the events plan on Events > Plan; it did not touch budget requests.)
  **Closed on the new site 2026-12-22, on Mason's word** ("Show the requests"): Treasury > Budgets lists
  each committee's request for the term with its reason, who sent it and when, beside the budget now set;
  a request for a semester with no term yet is counted in a note; and the treasurer's Home lists
  unanswered requests first under Needs you (answered means that committee has a budget for that term).
  The Streamlit app is unchanged, and a VP's category plan is still seen by the VP alone.
  **Taken out 2026-12-23, on Mason's word:** VPs do not ask for a budget. The treasurer sets it, they stay
  within it, and the treasurer monitors. The form on My Plan, its address (`POST /committee/plan/request`), the
  "Ask for your budget" step on My Committee, and the lists on Treasury > Budgets and Home are gone. The
  `budget_requests` table stays (it was empty on live); nothing on the new site reads or writes it. What this
  document says about requests elsewhere is the record of how they worked until then.
- **Events > Calendar stops with an error when no stored event belongs to a term** (`ais_fmd/views/Events.py`,
  `current = ... semesters[-1]`, an `IndexError` on an empty list). It happens when the only events synced are
  dated outside every term the site knows: a calendar export from before the first term, or a workbook
  whose sheet is for a term not added yet. The page then cannot be opened to sync a better file until a term
  is added on Treasury. An `if not semesters:` message before that line would fix it.
- **The Planner's "Adjust every committee" slider does nothing** (`ais_fmd/views/Planner.py`). Each
  committee's slider under "Adjust individually" has a key and is drawn on the first run with the top
  slider's starting value, 100. After that Streamlit keeps each one's own stored value and ignores the
  `value=` it is given, so moving the top slider changes no figure. Tried on the sample data: at 50% the
  page still showed Expenses $9,244.43 with $0.00 change, and every committee still read 100%. A treasurer
  who cut every committee by 20% there has been reading the uncut outcome. The fix is to write the new
  value into each `mult_<id>` key when the top slider changes (an `on_change`), as `shell.linked_slider`
  does for its pair.
- **Events > Plan: a cost typed into a suggestion that has none is ignored until the suggestion is added.**
  "Set a cost" on a card marked "No cost yet" or "Check this" stores the figures (`_edited` in
  `ais_fmd/views/EventPlan.py` even notes "the VP gave it a cost"), but `event_recommender.fit_to_budget`
  then leaves the suggestion out again because its kind has no cost on record or one to check. The card
  goes on saying "No cost yet", the totals and "Add all that fit" still skip it, and only adding it to the
  plan counts the typed cost. The new site behaves the same and says so in its message. The fix is in
  `fit_to_budget`: do not re-exclude a recommendation whose `excluded_from_total` was cleared.
- A suggestion added with "+" stores its per-person cost rounded to the cent beside a total worked out from
  the unrounded one (`Recommendation.as_planned_event`). Opening that event's editor and saving it untouched
  then moves its cost by a few cents a head: $212.58 became $212.68 for 52 people on the sample data. Both
  sites.
- `save_game_schedule` checks no role: its docstring says "Treasurer-only is enforced by the page". Both
  pages do enforce it; the backend would take the write from anyone a page let through.
- "Explain this" on Events > Plan is offered to the read-only President too, and each press is a metered AI
  call (`ais_fmd/views/EventPlan.py`). The new site does the same for now.
- My Plan's sentence reads "If your 0 planned events cost what you estimated…" when no events are planned
  (`ais_fmd/views/MyPlan.py`, `_projection`). The new site keeps the wording for now.
- Recording a statement balance writes no audit entry in either backend: `record_statement_balance` takes the
  actor and does not use it. The Audit Log page says no write path skips the log; this one does.
- **Transactions opens on an empty term whenever next term is set up ahead.** `ais_fmd/views/Transactions.py`
  starts the Semester box on the last term defined (`index=len(semesters)`), not on
  `terms.default_semester_index`, which exists for exactly this and which the other pages use. With Spring
  2027 defined in December the page reads "0 of 996 transactions match" until someone changes the box. One
  line on `staging`.
- **The Assistant's explainer describes a model that is not there.** `ais_fmd/views/Assistant.py` tells the
  reader "When a model is configured it only chooses the tool", and `ais_fmd/domain/assistant.py` names
  `assistant_model.py` as the chooser. No such file exists and the page only ever calls the keyword router,
  so outside the sandbox the page reads as if a model might be answering. Either the sentence goes or the
  chooser gets written.
- The Assistant's term-against-term chart is the budget chart with income passed as "Budget", so its legend
  reads Budget / Actual, hovering says "Budget: $…", and a term that spent more than it took in is marked
  "Over budget" (`ais_fmd/views/Assistant.py`, `charts.trend_bars`).
- The Assistant's answer tables show raw numbers (`4472.26`, `84.0591` for a percentage) and the column name
  `Committee_Name`; the same figures are formatted in the sentence above them.
- `ais_fmd/domain/assistant_pages.py` has no entry for Events > Plan, Events > Charges or Officer Access.
  Asked "where do I plan next semester's events?" the treasurer is sent to **My Plan**, which is in a VP's
  menu only (the table lets any role from officer up "open" My Plan and My Transactions); "where do I link a
  charge to an event?" gets All transactions; "where do I give someone access?" gets "I'm not sure". The new
  site prints such a page's name without a link.

### How a page writes (set in phase 2, the same on every page)

- The route that writes takes two gates, in this order: the page's own gate (a VP asking for a page that is not
  theirs is refused first), then `who.writer`, which lets the Treasurer and Admin through and refuses the
  read-only President like anyone else. A form that is not shown to someone is still refused if they send it.
- Every post must come from this site (`who.same_origin`, on the whole app since phase 0).
- Nothing is written unless every field reads cleanly. Otherwise the page comes back (422) with what was typed
  and what is wrong with each field.
- After a write the route redirects (303), and what the change did is said once on the page that follows
  (`render.flash`), so a reload repeats neither the change nor the message.
- A page that needs to remember something between two requests (a statement between upload and save) carries
  it in the page, signed with `who.signing_key()` and checked on the way back. Nothing is kept on the server,
  because on the host a second request may be answered by a different process.
- Tests for a write cover: each role that must be refused, with a check that nothing was written; a post from
  another site; what is recorded and under whose name; each field typed wrong; and a failure to save.

## Parity table

Every route below exists and is gated for the right roles since phase 0. "Not moved" means the address shows
a page saying it is still in the Streamlit app.

| Streamlit page (tabs inside it) | Who sees it | New route | Status |
|---|---|---|---|
| Home (`Home.py`; the old `Dashboard.py` merged into it) | Everyone but a VP, who lands on My Committee | `/` | **The plan on the spend pace: added 2026-12-31** here and on My Committee, not in Streamlit. Moved 2026-12-21. Compared with Streamlit on the sample data as Treasurer and President: every figure, chart, the scope and semester pickers and the budgets table agree. Differences, all meant: see "Home" under the table. Not yet seen by Mason |
| Dues (`DuesHub`: `Dues`, `Roster` for the treasurer) | Everyone but a VP | `/dues`, `/dues/roster` | Dues: moved 2026-12-21. Compared with Streamlit as Treasurer and President on the sample data, with and without a roster and dues prices: every figure, the 24 flagged payments, all four tables and the chart agree. Differences, all meant: see "Dues" under the table. Roster: moved 2026-12-22. Compared with Streamlit as Treasurer on the sample data with one made-up membership sheet: on the same stored roster the five figures, the four notices, the six tab labels and the likely match read the same word for word. The same sheet read by each site differs, and that is meant: see "Roster" under the table. Not yet seen by Mason |
| Transactions (`TransactionsHub`: `ImportStatement` for the treasurer, `Transactions`, `ReviewQueue` for the treasurer) | Everyone but a VP | `/transactions/import`, `/transactions`, `/transactions/review` | All transactions: the list moved 2026-12-21, and saving (category changes and event confirmations, Treasurer and Admin) moved the same day in phase 2. Compared with Streamlit as Treasurer on the sample data: the same rows in the same order, the same counts for each filter and search tried; a saved change writes the same two audit entries. Differences, all meant: see "Transactions" under the table. Needs attention: the Uncategorized list and its save moved 2026-12-21. Compared with Streamlit as Treasurer on the sample data: the same three counts, the same figures, the same 12 rows in the same order with the same suggestions and reasons; a booked row writes the same audit entries and the same training label. Disputed by VPs moved the same day: with three flags made on the sample data (a disputed event link, a "not ours", and one whose charge had moved since), the list read the same as Streamlit's word for word, and each verdict wrote the same audit entries. AI check flags moved the same day: with one made-up run in the sample data, the figures and the three open flags read the same as Streamlit's, apart from the "nan" noted below. A real run could not be made (the model is off on sample data). Differences: see "Needs attention" under the table. Import & review moved 2026-12-22. Compared with Streamlit as Treasurer on the sample data, with one made-up export read by both: the same status bar, the same 22 rows under Needs you in the same order with the same wording, the same totals, and after one choice the same totals again. Saved from the new site (29 rows, 3 of them with a choice, one rule booking corrected): Streamlit then listed the statement the same way and, given the file again, found every row already in the books. Differences: see "Import & review" under the table. Not checked: a Haiku run (the model is off on sample data), and a real export from the bank |
| Events (`EventsHub`: `Events` = Calendar, `EventPlan` = Plan, `EventCharges` = Charges; Plan and Charges for officers) | Everyone | `/events`, `/events/attendance` (new, not in Streamlit), `/events/plan`, `/events/charges` | **Game switches (football home, football away, basketball, baseball, from floridagators.com) and the schedule download (`/events/schedule.xlsx`): added 2026-12-31**, not in Streamlit. **Attendance: added 2026-12-31**, asked for by the membership VPs. **Pair one at a time (`/events/charges/pair`): added 2026-12-31**, not in Streamlit. It also lists, for a payment to a person, the events 31 to 90 days before it, so a late reimbursement can be matched (2027-01-01). **The event panel asks Yes or No for each guess (`/events/event/refuse`) and leaves a bar tab off a daytime event: changed 2026-12-31**, differs from Streamlit. **Plan: suggestions are one searchable list: changed 2026-12-31**, differs from Streamlit. **Plan: owner, stage and requests, and Send to calendar; Events shows what was sent: added 2027-01-01**, not in Streamlit. **Calendar: moved 2026-12-22.** Compared with Streamlit on the local sample database after syncing a made-up schedule workbook (18 events over three semesters) through the new page. As Treasurer: the two sync cards, the four tiles (13 events, 12 held; $0.00; average 38; 9 to match), October and December day for day, the nine suggested purchases with the same five ticked and the same reasons, and the Halloween Social's panel, all the same. Then, on the new site, one purchase linked, moved and unlinked from a panel and five linked from the table; Streamlit read the result back the same ($845.65 across 4 events, 4 left to match, the amounts on the chips), and again after a guess was confirmed ($948.91 across 5 events, $126.89 not yet confirmed). As Membership VP: the same tiles, month and three purchases to match on both, and the same wording. See "Events > Calendar: what differs". Not compared: Streamlit's List view cell by cell (it is drawn on a canvas), and the upload on Streamlit's side. **Charges: moved 2026-12-22.** Compared with Streamlit on the same local sample database. As Treasurer: December and October (Show: All) word for word, that is the summary line, the dollars-by-status strip, the count of each status, the by-committee table, every week's charges and events with their totals, the bulk-confirm button, and the open panel of a Probable link. Then, on the new site: a guess confirmed from its box, a charge linked from its panel, one linked by dragging it onto an event and taken back with Undo, and a link removed with a reason. As Membership VP: "Not this event" sent with a reason (after a too-short one was sent back). Streamlit, restarted, showed the VP the same month afterwards (2 of 5 confirmed, $214 confirmed, $240 in suggestions, the "Not this event: Halloween Social — sent to the treasurer today" note) and the same panel for that charge, history included. A VP's `?committee=7` is refused. Phone width: the list of events with their charges, no sideways scroll. See "Events > Charges: what differs". Not compared: dragging with a real mouse (the drop was sent by script), Streamlit's own confirm and undo buttons, the President's view on Streamlit. **Plan: moved 2026-12-22.** Compared with Streamlit on the same local sample database, after adding four semesters of made-up Membership events with purchases linked to them. As Treasurer, Membership's Fall 2027 word for word: the sentence and the bar ($0 of the $4,296, assumed budget $5,371), the figures line, the "no cost yet" note, August's calendar with the dashed GBM #1, the empty plan, the game days fold, "Suggestions · 11", the two switches, "Add all that fit (5 · $1,035.90)", and the GBM and Post-GBM social cards with their dates, "Happens" and "Cost" lines. Spring 2027 the same way, as Treasurer here against the Membership VP there (the VP's "your committee" wording is the same on both). Then, on the new site as Treasurer: a suggestion added with "+", moved a week with Alt+arrow, edited in the dialog (a bad time sent back with what was typed), a suggestion dragged to another day, skip, skip all, restore, figures typed into a suggestion, the share set to 70%, "Add all that fit" asked and answered, two games typed in (a Tailgate appeared on the home game's day), delete asked and answered, and Undo after each kind of change. As Membership VP and as President by reading their pages: no committee picker and no game form for the VP, `?committee=7` refused; "View only", no forms and a locked editor for the President, whose write is refused. Phone width: the month as an agenda, the plan as cards, the editor inside the screen, no sideways scroll. See "Events > Plan: what differs". **Phase 6 (2026-12-22) added the semester and week views and drags across months**, which Streamlit does not have; see "Events > Plan: the semester and the week". Not compared: Streamlit's own buttons pressed one by one (its page after each of the changes above), a drag with a real mouse (the drop was sent by script), "Fetch with AI" and "Explain this" against a real model (neither runs on sample data), the President's view on Streamlit |
| Planner (`Planner`) | Treasurer and President | `/planner` | Moved 2026-12-22. Compared with Streamlit as Treasurer on the sample data: the baseline sentence and the opening figures, and three scenarios set on both (dues $40 with 150 members and other income down $9,000; the same with Membership at 150% and Consulting at 0%; each term's own opening figures), all to the cent. Differences: see "Planner" under the table |
| Assistant (`AssistantHub`: `Assistant`, `Runbook` = Help; a VP gets Assistant without Help) | Everyone | `/assistant`, `/assistant/help` | Help: moved 2026-12-21. Compared with Streamlit on the sample data as Treasurer: the live figures and all four sections word for word, apart from the two additions listed under "Help" below the table. Assistant: moved 2026-12-22. Compared with Streamlit on the sample data as Treasurer and as the Membership VP: the examples for each, and the answers to the budget, spending, unpaid-dues, briefing and another-committee questions, word for word (both call `ais_fmd.domain.assistant.answer_question` with the same role and committee). President checked on the new site only; the sample site has no plain Member to switch to, so a Member is covered by the tests. Differences are listed under "Assistant" below the table. Not yet seen by Mason |
| My Committee (`Officer`) | Officers | `/committee`, `/committee/report` | Moved 2026-12-21. Compared with Streamlit on the sample data as the Membership, Operations and Marketing VPs, the President, and the Treasurer picking Operations in Fall 2024 (an overspent term): every word and figure on the page agrees, and "See the numbers" row for row. A VP naming another committee is refused on the page and on the report, before anything is read. Differences, all meant: see "My Committee" under the table. Not yet seen by Mason |
| A VP's own navigation (`nav.py`: `MyTransactions`, `MyPlan`) | VPs only | `/committee/transactions`, `/committee/transactions/download.csv`, `/events/plan` (`/committee/plan` goes there) | My Transactions: moved 2026-12-22. Compared with Streamlit as the Membership VP on the sample data: the freshness line, the semesters offered, and Charged, Received and Transactions for Fall 2026 and for all terms agree; a charge flagged here reached the treasurer's Disputed by VPs queue. Differences: see "My Transactions" under the table. My Plan: moved 2026-12-22. Compared with Streamlit as the Membership VP on the sample data: both views word for word and figure for figure before anything was saved (the four tiles, the bar's key, the sentence, the past Spring terms, the typical cost and the estimate), and a plan for each semester and a budget request saved here read back the same on Streamlit (the fit line, the chart's values, the donut's shares, the request and its form). Differences: see "My Plan" under the table |
| Treasury (`Treasury`) | Treasurer | `/treasury`, `/treasury/terms`, `/treasury/export` | Budgets and Export: moved 2026-12-22. Compared with Streamlit as Treasurer on the sample data: the three figures, each committee's stored amount and its "Spent · last term" note, and the six export sizes agree; a saved change reads back the same on both. Terms: moved 2026-12-22. Compared on the sample data: the table of terms agrees row for row; what this site saved (a goal, a closed term, a new term) Streamlit read back; the sponsorship chart holds the same goal and raised figures on both. Differences: see "Treasury" under the table |
| Alerts & Data Quality (`AlertsHub`: `Reports`, `DataQuality` for the treasurer), from the profile menu | Everyone but a VP | `/alerts`, `/alerts/report`, `/alerts/data-quality`, `/alerts/data-quality/rows` | Both views moved 2026-12-21. Compared with Streamlit on the sample data: Alerts as Treasurer (Fall 2026) and President (Spring 2025), the Board pack as Treasurer, and every Data Quality finding as Treasurer, word for word. Differences, all meant: see "Alerts & Data Quality" under the table. Not yet seen by Mason |
| Reconciliation (`Reconciliation`), from the profile menu | Everyone but a VP | `/reconciliation` | Moved 2026-12-21: the four figures, the periods that do not reconcile, the table of all periods, and "Record a statement period" for the Treasurer and Admin. Compared with Streamlit on the sample data as Treasurer: the figures and the problem period word for word, the table's rows by eye; recording a period gives the same sentence the domain writes for Streamlit. Differences, all meant: see "Reconciliation" under the table. Not yet seen by Mason |
| Settings (`SettingsHub`: `OfficerAccess`, `AuditLog`), from the profile menu | Treasurer | `/settings`, `/settings/audit` | Audit Log: moved 2026-12-21. Compared with Streamlit on the sample data as Treasurer: the four counts, the caption and the first rows match. Differences, all meant: see "Audit Log" under the table. Officer Access: moved 2026-12-22. Compared with Streamlit as Treasurer and President on the sample data: the same heading, form and empty state; after two people were added here, Streamlit listed the same two with the same roles and committees. Differences: see "Officer Access" under the table. Not checked: a Google sign-in, which the sample site does not have. Not yet seen by Mason |
| Sign-in, the profile menu, navigation (`auth.login_gate`, `shell.profile_menu`, `nav.py`) | Everyone | `/login`, `/logout`, `/auth/google`, `/profile/*` | Moved: Google and the treasury password, sign out, appearance, the sample site's person switcher and reseed. Google is tested with a stand-in for Google; a real sign-in waits for the host |
| Reimbursements (`Reimbursements`) | Deferred in the MVP, not in the menu | | |

### The parity check (phase 5, 2026-12-22)

Every page was built against the Streamlit page as the Treasurer, and the rows above say what was compared
then. Phase 5 went back over all of them for the other roles, both sites running on the same local sample
database, by now a busy one: 996 transactions, a second imported statement, a roster, dues prices, VP
flags and an AI flag waiting on the treasurer, synced events with linked and disputed charges, a saved event
plan and a game schedule.

How: for each page, every dollar figure outside charts and tables was collected from both sites and the two
sets compared, then the wording read side by side where a page says something a figure does not (the
read-only notice, empty states, refusals). Tables were compared when each page was built.

| As | Pages compared with Streamlit | Result |
|---|---|---|
| President | Home, Dues, Roster, all three Transactions views, Events (Calendar, Plan, Charges), Planner, My Committee, Treasury, Alerts & Reports, Data Quality, Reconciliation, Settings | The same figures and wording on every one. Where Streamlit shows a control greyed out (Save budgets, a flag's verdict buttons, Add and Skip on a suggestion), the new site leaves it out and says "View only". Streamlit refuses the President all of Settings; the new site lets them read the Audit Log (already listed under "Noticed in shared code") |
| Membership VP | My Committee, My Transactions, My Plan, Events (Calendar, Plan, Charges), Assistant | The same figures and wording on every one |
| Treasurer | Home, Dues, My Committee, Planner and Reconciliation again on Streamlit. On the other pages the Treasurer's figures on the new site are the President's, which were compared | The same (Streamlit's Planner also prints its slider's $150.00 limit). One difference found and changed on purpose: the Transactions list's opening term (see "Transactions") |
| Member | None in the browser | Neither site's sample mode has a plain Member to switch to. A Member is held by the tests: every route's gate (`test_access.py`), and each page's own Member cases |

Changed because of the check:

- The Transactions list opened on an empty future term, as Streamlit's does. It now opens on the latest term
  with transactions.
- A phone had no way to sort a table. Every sorted table now shows its sortable headings above the cards.

Not covered by this check: FMD Staging (`web/.env` is not filled in), a real Google sign-in (waits for the
host), dragging with a real mouse on the Events pages, and a screen reader.

### Staging's later changes, brought over (2026-12-22)

After the parity check, `staging` took five more PRs (#67, #69, #70, #73 and #71). `origin/staging` was merged
into `web` and both suites run on the result: the shared tests passed, and the new site's passed except two on
the Events calendar, whose "unsure" example (a pizza charge the night of a pizza GBM) the tightened matcher now
rates a sure match. The tests use a weaker example now; the site was not at fault. What each PR means here:

| On staging | On the new site |
|---|---|
| #67 Visual cleanup | Streamlit styling only. Nothing to bring: the new site has its own look (Glass) |
| #69 Charges matched by the real purchase date; #70 and #73 tighter matching rules | Shared code (`ais_fmd/domain`), so the new site has them from the merge |
| #70 "Not this event" and "No event needed" are remembered | Transactions' event ticks and the Events calendar's "Purchases that may belong to an event" now leave those out too (`repo.open_suggestions`). |
| #70 The Charges review: one question per charge, "Not this event" in one click, "No event needed", an event's possible charges | Moved, in the Glass look. See "Events > Charges: what differs from the Streamlit page" |
| #73 Home tied to the bank | Home's first figure reads "In the bank" only when a statement balance ties it, else "In the books, not checked against the bank". What sponsors still owe is added to the projection. Once the term is over no more spending is assumed, and the second figure is "{term} final" or "Once sponsors pay" |
| #73 Import asks "What did the bank say you had?" | The same card after a save and on a file with nothing new, `POST /transactions/import/balance`. The file's account, days and total come from the signed statement or the server's note of the save, never the form. It records the period as Reconciliation does and says whether the books agree |
| #73 Split charges are skipped on import | Shared code (`ais_fmd/domain/dedupe.py`), so it applies here as it is |
| #73 "Sponsorship expected in a term" | Treasury > Terms uses the same words. The button says "Save expected amount" where Streamlit says "Save", because this page has four forms |
| #73 "See the app as" a VP or the President | In the profile menu of a signed-in Treasurer or Admin, with a strip on every page that says whose view it is and "Back to my view" (`POST /profile/view`). The session holds only the view's label; each request looks it up again against who really signed in, so it only takes access away, means nothing in anyone else's session, and ends the moment they stop being a treasurer. Saves are recorded under their own email. The open sample site keeps its own "Signed in as" |
| #71 Storage for the hidden buffer | Already here: the new site's buffer was built on it |

#### Staging PR #74 (merged into `web` on 2026-12-23)

It merged without a conflict, and the shared suite passed on the result. The new site's did not: #74 removed
`vp_committees.shows_projected_burn`, which My Committee here still read, so every page a VP lands on failed
(35 tests). My Committee was brought in line in the same PR as the merge. What each part means here:

| On staging | On the new site |
|---|---|
| Instant saves: a click shows at once and is written in the background (`data/outbox.py`) | Streamlit only. `outbox.enabled()` is true only inside a running Streamlit app, so here every save still writes before the page answers, and a refusal is said on that answer. Nothing to bring: a save here never re-read every table |
| Home: one Semester picker moves the whole page | The picker sits beside the greeting and sets every figure (`/?semester=…`). "This term in detail" has no pickers of its own, so the committee Scope picker and `GET /home/detail` are gone; a `scope` in an old address is ignored. The line under the greeting says "starts", "week N of M" or "finished", the progress bar shows only while the term runs, and a past term's balance says which day it is for |
| Needs attention: choose an answer per charge, then one Apply button | Disputed by VPs and AI check flags are each one form with a bar that stays in view (`POST /transactions/review/flags`, `POST /transactions/review/checks`). See the two sections below |
| My Committee: small kinds fold into one bar; "Money received" and "Across semesters" are gone | The same. More than seven kinds fold into "N smaller kinds", and "All N kinds of spending" opens the whole list as a table, because a phone has no hover to read the folded bar with. "Projected burn" went with "Across semesters" |
| Plan: weeks start Sunday, suggestions behind a switch, itemized costs, basketball home games, Budget / Spent / Planned / Left | Brought over in its own PR. See "Events > Plan: what staging's #74 changed" below |

### Home: what differs from the Streamlit page

- The two pickers live in the address (`/?semester=Spring+2026&scope=Membership#term-detail`), so a view can be
  sent to someone. Changing one swaps only "This term in detail".
- The greeting goes by Gainesville's clock. Streamlit goes by the server's, which on a host is UTC.
- The committee budgets table is a real table with a Total row; on a phone each committee is a short card. An
  empty "Runs out" is blank, where Streamlit prints "None".
- **Between terms, Needs you tells the treasurer the next semester's budgets are not set (2026-12-23; not in
  the Streamlit page).** Once the latest term's last day has passed, a row leads the chores, after any budget
  requests: "Spring 2027 has no term or budgets yet" (to Treasury > Terms, at Add a term) while the term is
  missing, then "No budgets set for Spring 2027" or "2 committees without a budget for Spring 2027" (to that
  term's budgets) until every budgeted committee has one above zero. VPs plan the next semester in the break
  and Events > Plan shows them last year's figure as "Rough budget" until then (since 2026-12-23 My Committee and My Plan do too: `web/rough.py`). Treasurer only: the
  President is handed no chores, and nobody else has a Treasury page (`home._next_term`,
  `treasury.unbudgeted`).
- **A Needs you row wraps to two lines** where the Streamlit card cut it to one with an ellipsis, which hid the
  semester a row was about ("1 budget request for Spr…"). On a touch screen each row is 44px tall.
- A row in "Needs you" is a link. Where it names a tab the reader cannot open (a Member and the Review Queue),
  it goes to the tab of that page they can, which is where the Streamlit hub drops them too.
- The charts are the same figures (`ais_fmd/ui/charts.py`), drawn once for light and once for dark and picked in
  the browser. plotly.js comes from `cdn.plot.ly`, pinned to the version the installed `plotly` was built for;
  Streamlit ships its own copy. That is one request to someone else's server per visit, with no data in it.

Not compared in a browser: a Member (neither sample site has one to switch to; the tests cover what a Member is
and is not shown), the charts' hover text line by line, and real data (no `web/.env` yet).

### Transactions (All transactions): what differs from the Streamlit page

- The filters, the order and the page number live in the address. Previous and Next replace the page-number box.
- A click on Date, Amount, Details, Committee or Purpose reorders every matching row on the server, not only the
  200 on screen. A blank goes last either way.
- A Total row stays in view under the rows: net, money in and money out for everything that matches.
- On a phone each transaction is a card, the Total comes first, and the headings that sort sit above the
  cards as "Sort by" links.
- **The list opens on the latest term that has transactions in it.** Streamlit's opens on the last term
  defined, so it reads "0 of 996 transactions match" from the day next term is set up until its first import
  (see "Noticed in shared code"). An empty term still shows, empty, when it is picked.
- The note "Why this page no longer rewrites every row" is left out: it explains a bug the old editor had.
- Saving (`POST /transactions/save`): as in Streamlit, a save is compared with what the list showed and only
  the rows that differ are written, in one batch. Three things are stricter here:
  - What is stored is always one of a row's choices, so a purpose the list no longer offers, or a retired
    budget line shown as the committee it folded into, is never rewritten by saving the page it sits on.
  - A committee or purpose the form could not have offered, or a transaction that does not exist, and nothing
    at all is saved.
  - The event a tick confirms is worked out on the server from the matcher. Nothing the page sends names an event.
- Edits stay staged while the filters change, and are saved even for rows no longer on screen. Leaving the page
  with unsaved edits asks first. After a save the list comes back filtered as it was.
- Without JavaScript the Save button posts the page as it stands, which is why the comparison is the server's.

### Import & review: what differs from the Streamlit page

- **Where the statement is kept between steps.** The site keeps nothing between requests, so once a file is read
  its rows travel in the page as a signed field (`web/upload.py`) and every later step starts from that field.
  It is signed with the session key, names who read the file, and lasts 12 hours. The rows that are saved are the
  rows that were read: nothing else the browser sends about them is used. Only a row's committee and purpose are
  taken from the form, and they are checked against what the page offers. If the field cannot be read back (too
  old, someone else's, or the site restarted with no `WEB_SESSION_SECRET` set), nothing is saved and the page
  says to read the file again.
- **A button reads the file.** Streamlit read it the moment it was chosen.
- **Limits.** A file up to 4 MB and 750 new rows at a time, so the page stays under the host's 4.5 MB limit; a
  longer export is refused with a note to split it by date. Streamlit took 200 MB and any number of rows.
- **One page instead of three tabs.** Needs you is on top; Booked by Haiku and Booked by card roster or rules are
  folded sections under it. All of it is one form, saved by the bar at the bottom.
- **A row under Needs you stays a card.** Choosing a committee marks the card and shows the purpose that will be
  filled in; "Not yet" (or an empty list) undoes it. Streamlit folded the row to one line with Undo.
- **A suggestion on a retired budget line** reads "Operations · Meeting Food" and is booked that way, as on
  Needs attention.
- **Clearing Haiku's "Book as"** leaves the row with no committee, to wait in Needs attention. Streamlit moved it
  up into Needs you. Choosing a different committee in place does the same job here.
- **"Ask Haiku" from the review** starts the run directly (the button says how many rows and the most it can
  cost). Streamlit went back to the question screen first. A row the treasurer has already chosen a committee
  for keeps that choice; Haiku's answer is shown on it as a suggestion.
- **The totals follow each choice** by asking the server again (`POST /transactions/import/review`, which writes
  nothing). Without JavaScript there is a button for it.
- **After saving**, the AI check is on the page as on Needs attention; its buttons lead there, where a run's
  table is shown. The figures in the status bar come from the session and from the books.
- **The President** may read a file and sees how it would be sorted, with no controls. Streamlit showed the
  controls greyed out.
- The rows that were skipped as already stored are listed on the review too, not only on the Haiku screen.

### Needs attention (Uncategorized): what differs from the Streamlit page

- Which of the three lists is open, the period, the Show choice, the order and how many rows are shown live in the
  address: `/transactions/review?view=uncategorized&show=resolvable&order=oldest`. With no `view`, the page opens
  on the disputes when some are open, as before.
- Every row carries its choices from the start: the suggested committees as buttons with "Not yet" beside them,
  the full list, and the purpose. Streamlit swapped the card for a one-line summary with Undo once a committee was
  picked; here the card stays, outlined, and "Not yet" is the undo. The purpose picker appears once a committee
  is picked and says what will be filled in.
- A suggestion on a retired budget line reads "Operations · Meeting Food" and is stored exactly so: the committee
  the line folded into, keeping the line's name as the purpose, which is what an import stores for the same
  charge. It is not counted as overriding the suggestion. (Streamlit's single button stored no purpose and
  counted an override; its "Book all" did what this does. Listed above for Mason.)
- Only a row with no committee can be booked from here, checked when the save arrives: a row someone booked in
  the meantime is left as stored and the message says so. What the categorizer suggested is worked out again on
  the server for the training label; nothing the page sends is trusted for it.
- If some rows fall in a closed term, the rest are saved and their labels logged, and the message says both.
  Streamlit showed only the error and logged no labels for the rows it had saved.
- Choices stay while the filters change and are saved even for rows no longer on screen. Leaving the page with
  unsaved choices asks first.
- "Book all N as" needs JavaScript; everything else on the page works without it.
- Sorting is the Order choice, as in Streamlit; there is no table here, so no sort headings.

### Needs attention (Disputed by VPs): what differs from the Streamlit page

- One form for the whole list, sent by the bar at the bottom to `/transactions/review/flags`, as staging's
  page does since #74. A row with no decision is left alone. Each chosen row is checked against its flag as it
  stands when it arrives: still open, the committee one of those offered, the event one of that committee's
  within 30 days, and a charge that has moved since it was flagged cannot be moved again. If any chosen row is
  missing a detail nothing is saved, that row says what it needs, and every row keeps its choice.
- One the data layer refuses (a closed term) stays on the list with its reason, and the rest go through.
  Streamlit does the same.
- "Move it to", "Which event" and the reply appear once their decision is picked. That is CSS (`:has`), so a
  browser without it shows them from the start.
- "Keep the rest where they are" and "Leave the rest unlinked" need JavaScript, as does the count on the bar.
  Without it the bar reads "Apply decisions" and sends whatever is chosen. Clear is a plain reset button.
- One decision applied says what it did ("Moved to Consulting…"); several say "Applied N decisions."
- A flag someone else closed in the meantime says so. Streamlit said the verdict had been applied.
- "Open in Charges" is a link to Events > Charges with the month and the charge in the address, where that
  charge's panel opens.
- Recently closed is a plain table of the last ten; it has no sort headings.

### Needs attention (AI check flags): what differs from the Streamlit page

- A run is `POST /transactions/review/check`; nothing but that button starts one, and a test fails if loading
  the page ever does. What is sent, the ceiling on the button, and every refusal (model off, the month's cap,
  another run going) are the shared run's own.
- The table of what a run checked is shown by the run's number in the address (`&run=12`), so it is still there
  after a reload. Streamlit kept it for the session only.
- A flag with no draft says it is for the treasurer; it never shows "nan" (see the list above).
- Each flag takes one answer, "Fine as booked" or "I handled it", and one bar closes them all
  (`POST /transactions/review/checks`), as staging's page does since #74. "The rest are fine as booked" needs
  JavaScript.
- The President is told how many charges are waiting and is given no button.
- Where the reviews table does not exist the page says the check is not set up; Streamlit showed nothing.
- A run can take a while and the request waits for it. `web/vercel.json` allows 60 seconds; whether a full run
  fits has not been tried, because the model is off on sample data.

### Alerts & Data Quality: what differs from the Streamlit pages

- The semester and which half is showing (Alerts or Board pack) live in the address:
  `/alerts?semester=Fall+2026&view=pack`.
- An alert's action is a link only where the person can open the page it names. A Member sees "→ Record or
  correct the budget" as words, because Treasury is not theirs; Streamlit drew a button that led nowhere.
- The board pack downloads from `/alerts/report`. The preview is the same file in a frame, loaded when opened.
  The file is served sandboxed (`Content-Security-Policy: sandbox`), so it can never run script on this site.
- Data Quality fetches a finding's rows when the finding is opened, and each column heading sorts them on the
  server. Streamlit sent every finding's rows with the page and sorted in the browser.
- The disputed-mappings table has a Total row.
- The findings' text is written with a little Markdown in `ais_fmd/domain`. `render.prose` sets it (paragraphs,
  lists, bold, code, dashes) after escaping it.

### Reconciliation: what differs from the Streamlit page

- "Record a statement period" (moved 2026-12-21, phase 2) checks what was typed before it writes: a balance
  can be typed as on the statement ("$1,234.56"), and a slip marks its field and keeps the other four.
  Streamlit's number boxes started at 0.00, so an untouched box recorded a zero balance; here a blank is refused.
- The form says that the same account and dates again replace what was recorded, which is how both backends
  have always behaved.
- The table of all periods can be narrowed by account and by status, and each heading sorts it on the server.
  All three choices live in the address: `/reconciliation?account=Venmo&status=out&sort=-discrepancy`.
- The table has a Total row (periods, transactions, net discrepancy), and a period that is out of balance
  has its discrepancy and status marked.
- With no statement balances, a reader who cannot record one is told the treasurer does that.

### Treasury: what differs from the Streamlit page

- **Three addresses instead of three tabs**: `/treasury` (Budgets, `?term=FA26`), `/treasury/terms`,
  `/treasury/export`.
- **Budgets has a hidden buffer**, which the Streamlit page does not: see "A hidden buffer on budgets" under
  the design notes. With it at 0 the form saves what Streamlit's would.
- **Budgets: every committee's amount must be there and be an amount.** Zero or more, at most two decimal
  places, at most $1,000,000; "$1,250.50" and "1,250.5" are read as typed. Anything else comes back marked,
  with what was typed, and nothing is saved. A committee missing from the post is a problem, never a zero.
  Streamlit's number boxes could not hold a wrong value in the first place.
- **The committees read across, then down** (Treasury, President, Membership on the first row). Streamlit
  filled three columns top to bottom.
- **Export: each table is an address** (`/treasury/export/transactions.csv`), made when asked for and never
  cached. The same six tables, with the same columns. The President may download them, as in Streamlit.
- The cells of an export are written as stored, with no guard against a spreadsheet reading one as a formula:
  an export is a copy of the books, and amounts begin with "-".
- Not checked against the host: `transactions.csv` on the live data must stay under Vercel's 4.5 MB response
  limit. On the sample data it is about 180 KB for 1,000 rows.
- **Terms: one term is chosen once** (`/treasury/terms?term=FA26`, or a click on its row), and the four
  settings under it (dues rates, price dates, sponsorship goal, close or reopen) all show and change that
  term. Streamlit had a term picker in each form; two of them did not load the picked term's values (see
  "Noticed in shared code").
- **A rate that cannot be read is a problem, never dropped.** "35, abc" is refused; Streamlit saved 35.00 and
  said nothing. A rate must be above zero and at most $1,000; at most eight for a term.
- **Price dates must be near their term.** A date more than a year outside the term is refused as a typo in
  the year: every payment would otherwise be flagged. The rest is Streamlit's rule: both prices or neither,
  and with prices the last day of the early one.
- **An empty Goal box is "no goal".** Streamlit had a number box and a "No goal" tick; the tick started ticked,
  so a goal typed without unticking it was not saved. $0 is still a goal of nothing.
- **Closing asks first, and names the state it wants.** The post says "closed" or "open", never "the other
  one", so sent twice it does not undo itself. A closed term's sponsorship payments are shown without boxes.
- **Sponsorship history is two addresses** (`?history=table`). The table view lists each semester's payments
  under a fold; one Save per semester sends only the names that changed. A name is at most 120 characters,
  and a payment that is not one of that semester's sponsorship payments cannot be named through this form.
- **Adding a term is stricter, because a term cannot be changed or removed afterwards.** The id is two to ten
  letters and digits, stored in capitals; the id and the semester name must be new; the term is at most a
  year long; and its dates must not overlap another term's. Streamlit checked only that the id was not empty,
  the name had a season and a year, and the end came after the start.
- A save that changes nothing says so in a plain note ("FA26 already had those rates."), not in green.

### Officer Access: what differs from the Streamlit page

- **A change reaches someone who is already signed in.** A Google sign-in lives in a cookie for 12 hours. Each
  request now checks that person against the access list again (`who.listed_now`, at most once a minute per
  person and per server process; at once on the process that made the change). Removed, they are sent to sign
  in on their next page; given a different role or committee, that is what they have. The cookie can never give
  more than the list does. The password sign-in is not on the list and is not checked. If the list cannot be
  read, the cookie stands for that request. Streamlit kept whatever the person had until they reloaded.
- **The officer mailboxes written into the app are shown** (`ais_fmd/config/officer_roster.json`), read-only,
  under the list. They are access too, and they win over anything saved for the same address; the list says so
  on such a row. Streamlit showed only the people added on the page.
- **Only what the form offers can be saved.** VP, Treasurer or President; a committee that has a budget; a VP
  must have one. A crafted post for "admin", "member" or a retired budget line is refused (422). The email must
  look like one address (Streamlit asked only for an "@"); it is stored in lower case, as before.
- **Each row has its own Remove**, which asks first, and a **Change** that copies the row into the form.
  Streamlit had one "Email to remove" list under the table. Only an address on the list can be removed (409
  otherwise). No email is ever put in an address.
- **The President has nothing here**, as in Streamlit, and is refused (403) with Streamlit's words. On this site
  the Settings link in the President's menu opens the Audit Log. In Streamlit the President landed on the
  refusal and, because that page stops before drawing its heading, had no switcher to reach the Audit Log.
- The Role column reads "VP", "Treasurer", "President" as the form does; Streamlit showed the stored word
  ("officer").
- The note about Google sign-in points at `web/DEPLOY.md` (Streamlit's pointed at `HANDOFF.md`), and on the open
  sample site it says instead that nobody signs in there.

### Audit Log: what differs from the Streamlit page

- The filters, order and page live in the address: `/settings/audit?action=budget&txn=412&sort=actor&page=2`.
  The actor is carried as a short digest, never as an email, so no address reaches an address bar or a log.
- Every loaded entry can be reached, 100 to a page. Streamlit listed the first 500 of the 2,000 it loads and
  said nothing about the rest. When the load is full, the caption says older entries are not listed.
- The transaction search matches the ID's digits. Streamlit matched the ID as a decimal ("412.0"), so
  searching "0" matched every row.
- A blank is an empty cell, not the word "None". Long values wrap instead of running off the side.
- The moment is shown to the second in the zone it was stored in, whichever form the database returns it in.

### Help (the runbook): what differs from the Streamlit page

- The section showing lives in the address: `/assistant/help?section=close`.
- A page the text names is a link where the reader can open it (a Member gets Reconciliation and Alerts; a
  treasurer gets Import, Review Queue, Data Quality and Treasury too). Elsewhere it stays words.
- Reference has one more row ("This site": `web/`, its tests and `web/DEPLOY.md`) and one more sentence under
  Secrets pointing at `web/DEPLOY.md` for this site's own names. The rest of the text is unchanged.
- "Current mode" reads "Sandbox" on sample data and "FMD Staging, a copy of live" otherwise. The sandbox
  database is named by its place in the project, never by a full path: every member can read this page.
- The table of terms is plain (five rows; nothing to sort or filter).

### Assistant: what differs from the Streamlit page

What each role gets is the shared module's decision (`ais_fmd.domain.assistant.run_tool`), from the role and
committee of whoever is signed in. The page passes the question on and draws what comes back.

| Role | What they are answered |
|---|---|
| Member | The organisation's totals (budget spent, income, dues collected, term against term) and where things are. Any one committee's figures, any list of transactions and the names of who has not paid are refused |
| VP | Their own committee's figures and charges only; organisation-wide questions are answered from their own rows. Another committee by name is refused ("I can only share figures for your own committee"), and nothing in the address changes that. A VP with no committee is told why there is nothing. No Help beside it |
| Treasurer, Admin | Everything, including who has not paid dues (from the stored roster) |
| President | The same as the treasurer; "my committee" means the President's own budget line |

- **Asking is a GET**, so an answer has an address: `/assistant?q=How+much+has+Consulting+spent+this+month%3F`.
  The examples are links to the same. With scripts on, each answer is added under the last one, as Streamlit's
  conversation does; the address then holds the latest question, and reloading shows that one alone.
  "Clear conversation" is a link back to `/assistant`. Nothing is kept on the server, so there is no history
  to lose at a restart and none to leak between people on one machine.
- A question is at most 300 characters.
- An answer's table is a real table: money as `$1,234.56` (Streamlit's grid shows `4472.26` and `84.0591`),
  "Committee" for `Committee_Name`, long details wrapped, and one card per row on a phone. As on Streamlit
  the first 50 rows show; past that the page says how many more there are.
- "Check it on **Dues → Roster**" is a link where the reader can open that page here.
- "with committee: Consulting, start: 2026-12-01" where Streamlit prints the Python dict.
- The term-against-term chart's bars are named Income and Expenses. Streamlit borrows the budget chart for
  it, so its legend says Budget and Actual (see "Noticed in shared code").
- The explainer's last line reads "No model is contacted on this site", in every environment, because that
  is true of the code: the only chooser is the keyword router. Streamlit says so in the sandbox only.
- Not moved: the sandbox's "answer as the officer of" picker for a VP with no committee. The person menu
  already offers every VP.

### My Committee: what differs from the Streamlit page

- **Between terms a VP's pages open on the next one (2026-12-24, Mason; most VPs are new each semester).** The
  shared rule is the latest term with a charge in it, so a VP stayed on the old semester until the first new
  charge was imported. `web/freshterm.py`: once that term is over, My Committee, its report, My Transactions, My Plan
  and Events open on the next term the treasurer has set up, without last semester's nudges, flag updates or
  flagged charges. Everyone else keeps the shared rule, and so does the Assistant. Locking a term has no part in it.
- Reimbursements are not on the page (2026-12-23, Mason).
- The committee (for those who may pick one) and the semester live in the address:
  `/committee?committee=5&semester=Fall+2026`. A VP's address never needs the committee and cannot change it.
- "Download committee report" is a link to `/committee/report`, which builds the same file with the same
  function. It is gated and scoped exactly as the page is.
- Updates on flagged charges sit under the budget sections in a closed fold that says how many there are
  (2026-12-23, Mason: how the committee is doing on its budget is the more useful thing to see first).
- The spend bar, the Updates list and "See the numbers" are drawn by the template. The Streamlit versions
  (`ais_fmd/ui/committee_panels.py`, `ui/flags.py`) import Streamlit's components and cannot load here.
- "N charges need you" leads to Events → Charges by a link.
- **Between terms, a VP is shown what comes next (2026-12-23; not in the Streamlit page).** Once the last day
  of the latest term with charges has passed, a VP's own committee page leads with "Next: Spring 2027" and
  "Plan your events" (to Events > Plan on that semester), with how far it has got, from that committee's planned
  events and nothing wider. Not shown to the treasurer or the President, on an earlier term, or while the term
  runs (`committee.ahead`, `committee.term_over`).
- **The budget is one card (2026-12-23, Mason).** The three tiles, the note and the spend bar said the same
  figures twice. What a chart shows is behind a "?" (`_tip.html`), past terms are the table alone, and "You are
  seeing only your own committee" is gone.
- On a phone the tiles and the bar stack, and "See the numbers" becomes one card per term.

### My Transactions: what differs from the Streamlit page

- The filters, the order and the page live in the address:
  `/committee/transactions?semester=All&type=expense&q=hana&sort=amount`. The committee is never in it. It
  is the signed-in VP's own, and an address or form that names another committee or budget line is
  refused (403) on the page, the download and the flag, before anything is read.
- The table is sorted on the server by its headings, and shows 200 rows at a time with Previous and Next.
  The three figures and the download are always of the whole filtered list.
- "Download this list (CSV)" is a link to `/committee/transactions/download.csv` with the same filters. It
  builds the file with the same function and is gated and scoped exactly as the page is.
- Each charge has a "Flag it" link at the end of its row, which opens "This isn't ours" with that charge
  chosen. The Streamlit page has only the picker. The picker is still there, with the same 200 newest
  unflagged charges in view.
- A flag that is refused (a note under five characters, no charge chosen) comes back on the page as it
  was filtered, with the note and the charge kept. One for a charge that is not the committee's own is
  refused outright (403) by the route, and again by the shared `create_flag` if the route's check were
  ever lost. Both are tested.
- "Your flagged charges" is a real table: the note and the treasurer's reply wrap instead of being cut.
- On a phone the filters stack, and the ledger and the flagged charges become one card per row.

### Events > Calendar: what differs from the Streamlit page

- **Every view checked for layout and continuity (2027-01-01, Mason).** Checked at 390, 768, 1024 and 1440px for the
  treasurer, the president and a VP. Fixed: the plan's spreadsheet lists the same totals and remarks as its calendar;
  Home's "paid" count is the roster's, as on Dues; the Events calendar's weeks start on Sunday and its times are
  12-hour, as on Plan; the phone's bar charts put names and amounts above the bars (`static/charts.js`); a "?" never
  opens off the screen; long notes wrap; Help names pages as the menu does. Left as they are: "Uncategorized" counts
  differ between Needs attention (no committee, this app's imports) and Data Quality (no committee or no purpose, every
  row), and the board pack's "Outstanding items" counts more than its headline. Both are shared code.
- **Projected costs (2027-01-01, Mason).** What each committee put down as an event's cost in its plan shows on the
  calendar, in the list and in an event's panel, and "Projected costs" under the calendar lists every planned event,
  on the club calendar or not, beside what was spent (`web/projected.py`). The treasurer, admin and president see
  every committee's, a VP their own, a member none; the rows are read by committee, never hidden afterwards.
- **Matching purchases to events is the treasurer's job (2026-12-23, Mason).** A VP's calendar has no "Purchases to
  match" tile, no table of suggestions and no forms in an event's panel, and `POST /events/link` refuses a VP
  (403). What follows about a VP linking their own purchases was true until then. Events > Charges is unchanged
  for VPs. The two source cards are one folded line, "Where events come from".
- Everything chosen is in the address: the semester, the committee (or a VP's "my committee's events"), Month
  or List, the month, the confidence levels, the list's order, and the open event
  (`/events?semester=Fall+2026&month=2026-10&event=9`). A VP naming another committee there is refused.
- An event's panel is part of the page at its own address, so it can be sent to someone, and it works
  without JavaScript (it is then drawn under the page's heading). Closing it puts the reader back where they
  were on the calendar. What a panel write did ("Linked.", "Moved to Nov 10 · Sushi Social.") is said inside
  the panel, which stays open, as on Streamlit.
- List is a real table: sorted on the server from its headings, each event's name a link to its panel, with
  a Total row for attendance and spending. Streamlit opens an event from the list by selecting its row.
- On a phone the month is a list of the days that have an event, since seven columns do not fit.
- Syncing a file is two steps, as on Streamlit: read it, look at what it holds, then "Sync these events". The
  events read are held in the page for twelve hours, signed for the person who read them. A file past 2 MB or
  1,500 events is refused.
- Before any link is written the request is checked against what the page would offer that person, worked out
  again from the stored rows: a purchase the page did not list, an event that is not one of its choices, or a
  move to an event more than a month from the purchase is refused. The backend then checks a VP's lines again,
  as it does for Streamlit.
- If the backend takes some of a batch of links and refuses the rest, the page says how many of each.
  Streamlit reports the refusal and does not say the others were stored.
- **When no stored event falls in a known term the page says so.** Streamlit's page stops with an error
  there (see "Noticed in shared code").
- The "Link N purchase(s)" button counts as boxes are ticked. Without JavaScript it reads "Link the ticked
  purchases".

### Events > Charges: what differs from the Streamlit page

- **The treasurer can work the month as a table (2026-12-23, Mason; not in Streamlit).** "View: Table"
  (`look=table`) lists every charge not settled yet with its likely event, how sure and why; the ticked rows
  are linked by one `POST /events/charges/table`, all or none. Treasurer and Admin only, on the page and in
  the route.
What it does for each role, on both sites:

| | Sees | May change |
|---|---|---|
| Member | Not this view (Plan and Charges are for officers and up) | Nothing |
| VP | Their own committee's charges; every event, with money only on their own committee's | Confirm a guessed link on their own charge; link a charge nobody has confirmed to their own committee's event; turn a suggestion down in one click; file an unconfirmed charge as needing no event, and put it back; tick an event's possible charges. "Not this event" on a guessed or confirmed link removes it and sends the charge to the treasurer with a reason. Never moves, files or unlinks a confirmed link |
| President | Every committee's charges and events ("View only") | Nothing |
| Treasurer, Admin | Every committee's charges and events, and the by-committee table | Confirm, link, move and unlink anything; turn a guess or a suggestion down in one click; file and put back. "Not this event" with a reason is not theirs: it is how a VP asks them |

The review is the Streamlit page's (staging #70), built from the same shared code (`ais_fmd/domain/charge_links.py`):
the card that says how many charges are left, "Start reviewing", the panel that asks "Which event was this for?"
with the best match, the next-likeliest events, "No event needed" and "Another event", and an event's panel
"What did this event cost?". What differs:

- One answer in the panel brings up the next charge, with what was just done said once above it and "Go
  back". Streamlit keeps that in the browser session; here the next charge is at its own address and the line
  is in the signed session cookie, shown once. With none left the panel says "All done" (`&done=1`).
- The same answer given on the map (a box's ✓, a drag) stays on the map: forms in the panel carry
  `from=panel`, and only those move on.
- "Not this event" is `POST /events/charges/reject` for a suggestion (anyone who may answer) and for a
  guessed link (treasurer and admin). A VP's no to a stored link still goes to the treasurer with a reason
  (`/dispute`); the route refuses a VP who sends the one-click form for one.
- "No event needed" is `POST /events/charges/file`: one of the four kinds as radio buttons, an optional note
  (required for Other). A bad one comes back with what was typed. It stores only the label and the note,
  through `repo.reject_event_match(..., NO_EVENT, ...)`; "Put back in review" is `/unfile`, and "Undo last
  change" covers a filing too.
- "Something else?" is two folds, "No event needed" and "Another event", where Streamlit has a row of pills.
  The first is open when the charge matched nothing.
- An event's card opens that event's panel (`&event=12`) where it used to go to the Calendar; the panel has
  the Calendar link. `POST /events/charges/event` takes only charges the panel offers that person for that
  event, worked out again on the server: a guess stored for the event is confirmed, any other is linked. A
  VP sees another committee's event with no charges and cannot send one.
- "Confirm N likely" asks inside the review card (`&bulk=1#review`). The filter's middle choice reads "Done"
  (confirmed or filed); its address keeps `show=confirmed`.
- The line key lists only the kinds of line on screen.

- Everything chosen is in the address: the month, the committee, Needs review / Confirmed / All, the open
  charge, and the step it is on (`/events/charges?month=2026-10&show=all&charge=949&step=unlink`). A VP naming
  another committee there is refused, on a visit and in the address a form says it was sent from.
- A charge's panel is part of the page at its own address, so "Open in Charges" on other pages can link
  straight to it. Opening and closing it draw the page again and put the reader back where they were; after a
  change the map comes back with what happened said at the top and the focus on that charge.
- The lines, the hover highlight and dragging need JavaScript. Without it the month is shown as the list a
  phone gets (each event with its charges under it), and every charge and button still works, since they are
  links and forms. Whatever a drag does, the panel's list of events does too, from the keyboard.
- The by-committee table is a real table with a Total row; a committee's name is a link that narrows the map
  to it (Streamlit selects a row). Its dollars are rounded like the strip above it ($127); Streamlit's grid
  cuts the cents off ($126 for $126.89).
- The bulk confirm asks first, then "Yes, confirm them" sends the charges the question listed. The server takes several at once only when every one is a strong or probable match in that
  person's month; a weak guess is confirmed one at a time.
- Before anything is written the request is checked against the month as that person sees it, built again
  from the stored rows: a charge that is not in it, an event the page did not offer for that charge, a link in
  the wrong state. The backend then checks a VP's lines again, as it does for Streamlit.
- If the backend confirms some of several and refuses the rest, the page says how many of each.
- The one "Undo last change" is kept in the signed session cookie for whoever made the change, as Streamlit
  keeps it for the browser session. It covers what Streamlit's does: a link made from nothing or from a
  suggestion, and the treasurer's move of a confirmed link.
- A "Not this event" reason that is too short or too long comes back with what was typed. An unlink reason
  is limited to the 200 characters the backend keeps (see "Noticed in shared code").

### Events > Plan: what differs from the Streamlit page

What it does for each role, on both sites:

| | Sees | May change |
|---|---|---|
| Member | Not this view (Plan and Charges are for officers and up) | Nothing |
| VP | Their own committee's plan and suggestions, for any semester on offer | Their own committee's plan: add, edit, move, delete, skip and restore suggestions, the share of the budget, undo. Not the game schedule |
| President | Any VP committee's plan ("View only"); an event opens with every field locked | Nothing |
| Treasurer, Admin | Any VP committee's plan | Everything a VP may, for any committee, and the semester's game schedule (typed in, or fetched with AI) |

- Everything chosen is in the address: the semester, the committee, the month (or the span and the week), a budget typed in to plan against, and the open event or suggestion
  (`/events/plan?semester=Fall+2027&committee=5&month=2027-09&open=p:12`). A VP naming another committee is
  refused, on a visit and in the address a form says it was sent from; the repository is told a VP's
  committee from who they are, so it refuses too if a route ever let one through.
- **Every change is saved as it is made**, as on Streamlit. What is not saved is the same as there: a
  suggestion dragged to another day belongs to whoever dragged it, for that visit (the signed session cookie,
  at most eight at a time), until they add it.
- The editor is part of the page at its own address. A day's number is a link that opens it for that day
  (Streamlit takes a click on an empty day); a chip is a link to its event. Without JavaScript the editor is
  drawn in the page and everything still works, since every chip, day and button is a link or a form.
  Dragging, the Alt+arrow moves and the "+" key need scripts; the editor's date field does the same job.
- "Delete event" and "Add all that fit" ask at their own addresses (`&step=delete`, `&addall=1`) and the
  answer is a form. "Add all that fit" sends the suggestions the question listed, and the server takes them
  only if every one is still among those it would offer.
- Before anything is written the request is checked against the plan as that person sees it, built again
  from the stored rows: a planned event that is not in it or a suggestion the page no longer makes is
  refused ("The plan has changed since you opened it").
- The share of the budget has a "Save share" button; Streamlit saves as the slider is let go. The budget to
  plan against (when none is set) goes in the address and is never saved, as there.
- The one "Undo last change" is kept in the signed session cookie for whoever made the change on that
  committee's semester. It covers what Streamlit's does. After a skip or a restore it puts back only what
  that change touched; Streamlit puts the whole skipped list back as it was.
- **Suggestions are one list that opens from a button above the calendar** (2026-12-31, asked for by the membership
  VPs; differs from Streamlit). A line is a kind of event: when it was last held, what it cost then and on average, from
  the charges linked to it ("No charges linked" when there are none). One-offs and free outings are in the same list, so
  the three groups and the two switches are gone, and so is the column they stood in: the calendar has the full width.
  Picking one opens it filled in, with its past events; adding every date of a kind and dropping it are there too.
- The game form says a game comes off by clearing its opponent (Streamlit deletes a row of its grid).
- "Explain this" is drawn only where it can run (a model switched on and a key set), and answers in the
  editor without drawing the page again.
- Under 640px the month is
  an agenda of the days that have something, and the plan's rows are cards.

### Events > Plan: what staging's #74 changed (2026-12-23)

Staging's Plan page was reworked in #74, and this page follows it, in the Glass look:

- **Budget, Spent, Planned, Left.** The top of the page is those four figures and one bar: what is spent is
  solid, what is planned is striped, and a tick says "Plan up to here (80%)". Planned counts only events
  still to come, because once an event's day passes its real charges are under Spent. One sentence under the
  bar says what to do ("You can plan about $X more", or that the plan is past the mark or past the budget).
  The share of the budget is under "Budget settings".
- **Suggestions are off the calendar until asked for.** "Show them on the calendar" (`&suggest=1`, under More in the suggestions
  list) draws them. The "+" on a suggestion opens it filled in, so nothing is
  added by one stray click. The form for typing people and costs into a suggestion (`POST /events/plan/tune`) is gone; the editor
  does that job.
- **A cost is a rough figure or a list of items.** "Itemize the cost" holds up to 40 lines (name, price each,
  how many) that add themselves up, with "Add one per person (N)". With items, their total is the cost and
  the rough figure is not read. Buttons under the field offer what the kind cost before ("Usual $213",
  "Mar 2026 $175"). The list is stored with the event (`plan_costs`), survives a move, and comes back with
  Undo. Without scripts the editor shows spare empty lines and the server does the sum.
- **Club calendar events open.** One already on the club calendar opens filled in, takes a cost, and is saved
  as a plan row tied to it (`suggestion_key = club:<id>`), so the calendar shows one chip for it. Opening or
  saving it again is the same row, never a second. The club calendar's own event is not changed.
- **Men's basketball at home** is listed under Game days from the shared schedule (`config/basketball_games.json`).
  A game opens an event filled in for that day (`open=game:2027-01-20`), saved with that key, and the line
  then opens the planned event. Football keeps the treasurer's form, in football semesters only.
- **Weeks start on Sunday**, in the month, the semester and the week.
- In January, May and August the term in hand is the semester first offered, as on staging.

Each of these has a test per role in `web/tests/test_event_plan.py`: a VP, the treasurer and an admin add an
itemized event, cost a club event and start one from a game; the President opens them read-only and a save is
refused; a VP naming another committee is refused for a club event too.

### Events > Plan: the semester and the week (phase 6, 2026-12-22)

New on this site; the Streamlit page has the month only.

- **Three spans, one calendar.** Month (as before), Semester and Week are links above the calendar and
  `span=` in the address: `/events/plan?semester=Fall+2027&committee=5&span=semester`, or
  `&span=week&week=2027-09-19` (any day names its week; a week outside the semester is brought back inside
  it, as a month is). Changing the span keeps the reader near where they were: a month opens on the week it
  starts in, a week on its month.
- **Semester:** every week of the term in one run, Sunday to Saturday, each month named on its first day and
  shaded alternately. Chips show the title only, so the whole term fits; the costs are in the plan's table
  under it and on each chip's tooltip. There is no Previous or Next: it is all there.
- **Week:** seven tall days with each event's cost, people, time and place. Previous, Next and Today step by
  a week.
- **Dragging across months.** In the semester view any day of the term is a drop target, so an event goes
  from September to November in one drag. In the month view the days of the neighbouring months shown
  beside it take a drop too (dotted, with their number) when they are in the semester, and the page turns to
  that month. Days outside the semester take no drop in any span; the server refuses them as well ("That
  day isn't in Fall 2027…"). After a move the page stays in its span: the semester stays the semester, a
  week turns to the week that now holds the event, a month to its month. Undo does the same.
- The keyboard is the same in all three: arrows between days, Alt+arrow to move an event a day or a week.
- **One saved plan per committee and semester.** This was already how the plan is stored
  (`planned_events`, one set of rows for a committee and a semester, also what My Plan lists): the VP and the
  treasurer open the same rows and either may change them, and the President reads them. What phase 6 adds is
  that the page says so, above the plan's table, and says who last changed an event on it and when ("Last
  changed by you on Tue Dec 22", or the other person's sign-in address). Nothing about a saved event is per
  person. A suggestion someone has dragged but not added is still theirs alone until they add it, as on
  Streamlit.
- Two people editing at once (Membership and Consulting have two VPs each): every save rereads the plan first
  (`eventplan.reread`), since the host may answer each person from a different copy of the site. The planner's
  editor and each spreadsheet row carry what they were drawn from. In the spreadsheet a cell only one person
  changed is kept, whoever saved last. A cell both changed, or an event the other changed while it was open in the
  editor, is asked about once, naming who and what; the second save goes through. Undo leaves an event alone if
  someone else has changed it since. There is no live update; the other person's change shows on the next page
  load. Two saves in the same fraction of a second are not caught: the later one wins.
- Phone: the semester is one list of the days that have something, with a heading for each month; a week
  is the same list for seven days. There is no dragging on a phone; the editor's date field moves an event
  to any day of the term.
- A VP naming another committee is refused in every span, on a visit and in a move sent from one
  (`test_a_vp_asking_for_another_committees_semester_or_week_is_refused`).

Checked in the browser on the sample data as Treasurer, Membership VP and President: the three spans; a drag
from September to October in the semester view and its undo; a drag from August onto September 2 in the
month view and its undo; the week's times and places; 375px wide for the semester and the week (no sideways
scroll). Not checked: a drag with a real mouse (the drop was sent by script, as before); two people signed
in at once with different addresses (sample people share one address, so the page says "you" for all of
them there; the tests cover the VP and the treasurer by name); a touch drag, which the page does not offer.

### The design (phase 7, 2026-12-22)

The site's look is **Glass**, after Apple's: the navigation floats as one capsule the page scrolls under,
and cards and tables are panes of frosted glass over a pale wash of the two school colours. Blue acts and
orange warns. Type is the device's own face. The rules, the colours and the reasons are in `DESIGN.md` at
the top of the repository, which is the file to read before styling a new page.

**How it was chosen.** Four directions were built as stylesheets laid over the old one and switched on for
one browser at a time at `/design`, so each could be judged on the real pages with the real data: Ledger
(dense and ruled, 18 rows of Transactions on a 1211 x 908 screen), Statement (calm, a blue field behind
each heading, 10 rows), Gameday (white, black and a band of Gator orange, 10 rows) and Glass (11 rows; the
look carried over from Streamlit showed 13). Mason picked Statement, asked for a direction after Apple's
glass to compare with it, and chose Glass. The preview page, its bar, the cookie and the other three
stylesheets are deleted (PRs 60 and 61 have them).

**What making it permanent changed.**

- Glass's rules are folded into `web/static/fmd.css`, each beside what it styles. The old look's values
  that Glass replaced are gone; there is one stylesheet and no layering.
- The orange `--accent` is split into two names. `--action` (blue) is the thing to press, the choice made
  and the focus ring; `--attention` (orange) is over budget, an error, something to look at. Every use of
  the old accent was decided one by one: six stayed attention and the rest became action. A row with an unsaved
  change is tinted blue, to match the blue Save bar.
- Charts take the site's ink, rules and typeface on the server (`web/charts.py`, `SITE`), in place of the
  swap the preview did in the browser. The figures themselves are still the shared ones.
- The site's typeface is the device's own; Inter is loaded for a device with neither San Francisco nor
  Segoe. Onest is no longer loaded.
- A dropdown's arrow is drawn in each appearance's own ink. It was a fixed grey that all but vanished in
  dark appearance.

**Less transparency.** Where the device asks for less transparency (an accessibility setting; it is on
on Mason's Mac) or the browser cannot blur, every pane is solid: the same layout with nothing showing
through. On such a device the profile menu shows one more choice under Appearance, **Transparency**:
"Follow device" or "Show glass". It sets a cookie (`fmd_glass`) for that browser only. It is not shown
anywhere the device has not asked, because there is nothing to choose.

**Where the permanent look differs from the preview, on purpose.** The preview's rules outranked every
page's own, so in a few places it flattened spacing a page had set for a reason. Those pages keep their
own: the reconciliation table's narrow columns, wrapped table cells, list cards (Alerts, Needs
attention), the semester view's small days, and the "waiting" card. Tiles that are tinted by status (on
track, over) keep their tint, which the preview had lost. The Calendar / Suggestions switch on Events >
Plan is again shown only on a phone, where the two cannot sit side by side; the preview showed it on a
desktop too, where it did nothing useful.

Checked in the browser on the sample data as Treasurer, with "Show glass" on (this Mac asks for less
transparency): every element's computed style on 20 pages at 1280px and 12 pages at 375px compared with
the preview, with only the differences above left; Home, Reconciliation, My Committee, Events > Plan
(semester) and Charges looked at, light and dark; the profile menu with Transparency; Dues and Plan at
phone width. The tests measure every text colour on every ground, including each pane over the wash.
Not checked then: see the pass below, which took most of this list.

**The pass after it merged (2026-12-22).** Every page each person can reach was loaded by script and
measured: 53 addresses as Treasurer (at 1280px and 375px, each in light and dark), 52 as President and
29 as a VP (at 1280px in light and 375px in dark). For each: the contrast of every piece of text against what is actually behind it (each pane over each
colour of the wash), text under 11px, anything wider than the screen, anything to press under 24px, and
what a screen reader is given (one `h1`, headings in order, a label on every field, a name on every
button and link, charts announced by their label, a skip link; this last on 28 pages as Treasurer and 9
as a VP). What it found, all fixed:

- Weekend day numbers on the Events calendar were dimmed to 3.6 to 1. They are no longer dimmed.
- A past event's time and count were 4.0 to 1 in dark. They take the stronger ink.
- Sort links in table headings, "Open ..." links on Alerts, fold headings and text buttons were 15 to
  23px tall. All are at least 24px (32px for a fold heading on a phone), and a calendar day's number
  answers a little past its edge.
- The focus ring was the action blue, 2.9 to 1 where it crossed the orange of the wash in dark. It is
  now `--ring`, the stronger step of the same blue: at least 3 to 1 on every ground in both appearances.
- The Not found and No access pages had no main heading, and Not found showed someone signed in no
  navigation, only "Sign in". Both have a heading; Not found now finds out who is asking and keeps
  their navigation (a stranger still sees only the way to sign in).
- On a phone, the "waiting" card on Needs attention was indented twice, and a period or a row count
  that wrapped under its heading began with a stray dot (Reconciliation, Data Quality). The dot is gone.
- In the week view of Events > Plan, a suggested event's details were squeezed into half a column beside
  its add button and wrapped a word at a time. Only the name steps aside now.

Looked at by eye afterwards: Assistant, Planner, Needs attention, Import & review, Roster, Alerts,
Events (light and dark), Treasury, Charges and Reconciliation (dark), the profile menu with
Transparency, a VP's My Transactions, My Plan and week plan; at phone width Home, Transactions, Charges
(dark), Treasury, Reconciliation, Needs attention, Planner, My Committee, Events, Officer Access, Data
Quality and the Runbook; the ring on the keyboard's path through the navigation. Both test suites pass.

**On an iPhone (2026-12-22).** Opened in Safari on the iPhone 17 Pro simulator, light and dark: Home,
Transactions, Events > Plan and Charges, the profile menu, a search typed on the keyboard, a dropdown
chosen from the system menu, and a suggested event added and undone by touch. The glass, the blur, the
wash and the device's own typeface all draw as in Chromium. What it found, all fixed:

- **Safari zoomed the whole page in when a field took focus, and left it zoomed.** It does that for any
  field under 16px, and the site's were 13 to 15px. Chromium's phone mode does not do it, so nothing
  before this showed it. On a touch screen every field is now 16px.
- The "Target 80% · budget assumed" label over the plan's budget bar ran past the card's edge at this
  width. It is shifted by as much of its own width as the tick is along the bar, so it cannot leave it.
- A planner card that took focus drew two rings, one round the card and one round the name inside it.
- On Charges, the line of counts ended in a stray dot where the drag hint is hidden.

The sample site answers only at `127.0.0.1` on the simulator: the server listens on IPv4, and Safari
tried `localhost` over IPv6 and waited.

**The phone's navigation (2026-12-22).** Mason's note on a screenshot: the bar looked wrong on a phone. Tabs
were cut off hard by the capsule's curve at both ends ("Ev nts", "Ass"), and the profile's name took two
fifths of the width, leaving room for two tabs. Now a tab on a phone is its word alone and the profile is
its icon, so three or four show; at any width the edge the tabs run past fades out. Looked at on the
simulator in light and dark (Home, Planner, the menu open), and measured in Chromium at 375 for the
Treasurer, the President and a VP on their first, a middle and their last tab: the tab you are on is always
whole and in view, and nothing scrolls sideways. A bar at the bottom was not built: Safari on an iPhone
floats its own there.

**A More menu for the tabs that do not fit (2026-12-23).** Mason, after signing in on the hosted site: on a
narrower screen, and for the treasurer most of all (eight tabs), collapse some tabs into a "More" so the bar
is not a sideways scroll. The page's script now measures the bar and moves the tabs that do not fit into a
More menu at its end, last tabs first. The tab for the page you are on always stays in the bar, and a short
tab takes any room left over. It is measured again when the icon font arrives and when the window's width
changes. More and the profile menu close on Escape or a click elsewhere, and opening one closes the other. On
a phone the menu opens across the bar. Without scripts More stays hidden and the bar scrolls as before.
Measured in Chromium as Treasurer at 1024 (six tabs, two under More), 768 (four and four) and 375 (three and
five; on Treasury: Home, Treasury and six), and as a VP at 375 (two and three): nothing scrolls sideways.

**A chart that could be stretched (2026-12-22).** Mason, on the simulator, found the My Committee bars all
running the full width with no amounts, and asked how he had changed them. Half the shared charts lock
their axes and half do not; on the ones that do not, Plotly's default is that a drag zooms into what was
dragged over, so a thumb scrolling past rescaled the picture with no way back but a reload. `web/charts.py`
now locks both axes and turns dragging off on every chart it draws, and the script that draws them turns
off the wheel and the double tap. Tried at 375: a drag and a double click leave the scale as it was. The
same chart's largest amount ("$1,128 · 44%") also ran off the card at that width; the page now puts a
kind's bracketed half on a second line and gives the amount its room.

**A manual (2026-12-22).** `docs/manual.md`: how the site is used by a VP and by the treasurer, on a
computer and on a phone, and who hands what to whom. Written from the pages as each role sees them. It
says plainly that a VP's budget request is shown to nobody yet (see "Noticed in shared code").

**A hidden buffer on budgets (2026-12-22, Mason's idea).** Committees spend what they are shown, and a
little more. So the Treasurer now types each committee's real budget on Treasury > Budgets with one
percent for the term; the site saves the budget less that share, and keeps what was held back in
`budget_buffers`. Three decisions worth knowing:

- *The stored budget is the smaller number.* `committeebudgets.budget_amount` is read by every VP page
  here and by the Streamlit app, so it had to stay the figure a VP sees. Nothing a VP opens changes.
- *The buffer is its own table, not a column on `terms` or `committeebudgets`* (the first plan). Both of
  those are read whole by VP pages, the exports and the Assistant; a table nothing else reads cannot leak.
  It stores dollars per committee as well as the percent, so the real budget is an addition and never a
  figure worked back from a rounded one.
- *Only Treasury > Budgets and Home use it*, and only for the Treasurer, President and admin: the three
  figures and boxes on Budgets are real budgets, Home's cash projection counts budgets in full, and
  "Committees to watch" tells "over, inside the buffer" from "truly over". Alerts, the board pack, the
  Planner, the Assistant and the exports still work from the figure a VP sees.

Without the table (FMD Staging today) the page says the buffer cannot be set there, and budgets save as
typed. If the Treasurer changes a budget in the Streamlit app after a buffer is set, the dollars held back
stay as they were. A VP's test: every page a VP or member can open is fetched after a buffer is set and
must not contain the word or either real figure (`web/tests/test_budget_buffer.py`).

**Running on FMD Staging and on sample data at once (2026-12-22).** Mason filled in `web/.env`, so the
`web` preview server now starts on FMD Staging and asks for the treasury password. Claude does not read
that file or sign in there. `.claude/launch.json` has a second entry, `web-sample` (port 8002), which
ignores `web/.env` and serves the sample data, for looking at a change. Nothing has yet been looked at
on FMD Staging by Claude; Mason signing in there is the first check of the site on the real shape of
the data.

Not checked, and why: Firefox; a real phone in a hand (the simulator draws what Safari draws, but says
nothing of speed or of how the blur costs the battery); an iPad; how fast the blur draws on an old or
low-powered device; a screen reader actually reading a page (the structure it reads was checked, not the
reading); a member's pages by eye (the sample site has no member to switch to; their tests pass); Inter
on a device with no system face. Left as it is: tables have header cells but no caption, so a screen
reader names a table by the heading above it.

### The check against staging after #74 (2026-12-23)

Mason asked for a thorough check between the staging app he had been working on and this site.

- **The code.** `origin/staging` has no commit that `origin/web` lacks: #74 and #31 were merged in, and
  PRs 79 and 80 carried #74's Home picker, Needs attention bar, My Committee and Plan changes into the pages.
- **Both sites on the same sample database**, the Streamlit app run from this checkout (which is staging's
  code): Home as Treasurer (bank balance, term final, dues paid and collected: the same; "Needs you" is 12
  here and 11 there, the extra row being the budget request, which only this site has). Events > Plan for
  Membership in Spring 2027: Budget (assumed) $6,582, Spent $0, Planned $254, Left $6,328, "You can plan about
  $5,012 more", 7 suggestions, and the same three entries in January, on both. The plan row was written on
  this site with two cost items and reads "$254.00 (2 items)" in Streamlit, so an itemized cost goes both ways.
  My Committee as Treasurer (Treasury, Fall 2026): word for word, apart from this site's caption under the
  pace chart.
- **The hosted site on FMD Staging**, in Mason's Chrome, signed in as he left it, reading only: all twenty
  pages and views answer 200 with no error on them, as Admin and in the borrowed Membership VP view. Home's
  budgets table for Fall 2026 is the same, committee for committee and to the cent, as `budget_vs_actual` run
  on FMD Staging from this checkout (Membership $5,300.00 budget and $6,499.72 spent, and the six others), and
  My Committee for Membership shows the same two figures. After PR 81 deployed: six tabs and More at 1,027
  wide, the page in hand kept in the bar, and "Updates on flagged charges (5)" folded under the budget.
- **After #83 deployed**, in the borrowed Membership VP view: My Committee leads with "Next: Spring 2027",
  "Fall 2026 ended Dec 12.", one event planned (about $28.46) and the budget request not sent yet; My Plan
  opens on "Next semester · Spring 2027". No errors, no sideways scroll.
- **After #85 deployed**, in the Admin's own view: Home's Needs you leads with "No budgets set for Spring
  2027", to that term's budgets, ahead of the four committees over budget; no row is cut.
- **Not done:** the staging Streamlit app on the same real data. Its address
  (aisfmd-staging.streamlit.app) answered "You do not have access to this app or it does not exist" for the
  account signed in to Chrome, and Mason's own open tab is in a window this session cannot read. Nothing
  that writes was pressed on the hosted site, so saves there were not exercised.

### Speed: moving between tabs (2026-12-23)

Mason, after a night on the hosted site: "will the loading speed between the tabs get faster? it's loading
kinda slow." Measured first, on the hosted site with FMD Staging behind it, from his Chrome, each page asked
for twice and the second time kept (so the database's answers were already remembered):

| Page | Before, warm | After (#82 on the host) |
|---|---|---|
| Home | 852 ms | 140 ms |
| Events (calendar) | 1,035 ms | 230 ms |
| Events > Charges | 972 ms | 85 ms |
| Transactions (all) | 413 ms (551 kB of page) | 545 ms (the same page; not touched) |
| Events > Plan | 313 ms | 140 ms |
| My Committee | 266 ms | 95 ms |
| Dues | 259 ms | 300 ms (not touched) |
| Treasury | 217 ms | 265 to 350 ms (not touched) |
| Planner | 202 ms | 245 ms (not touched) |
| Assistant, Alerts, Settings | 56 to 92 ms (what a page costs when it works nothing out) | 64 to 80 ms |

The After column is the same measurement an hour later, after #82 deployed: each page asked for three times,
the second and third shown. The first asking of Events, Charges, Plan and My Committee after the deploy took
1.1 to 1.5 seconds, which is the working-out being done once; Home was already 117 ms. The pages #82 did not
touch moved by 40 to 130 ms either way, so that much is the host's own spread from one run to the next.
A whole page change in Chrome, My Committee: the answer in 115 ms, the page finished at 288 ms, and the
stylesheet and both scripts taken from the browser's own cache (0 ms, nothing transferred).

On top of that every page asked the server again for the stylesheet and each script (56 to 330 ms apiece),
and a page opened with nothing remembered read its tables one after another: eleven reads, 1.7 seconds.

Four causes, and what was done about each:

1. **Static files were asked for on every page.** They are served by the site itself, and nothing told the
   browser it could keep them. A file's address now carries a fingerprint of what is in the file
   (`render._static`; it was the file's time, which on the host is the build's time for every file), and a file
   asked for by that address is answered `Cache-Control: private, max-age=31536000, immutable` (`app._Stamped`).
   `private` because the session middleware re-sends a signed-in person's cookie on every answer. In Chrome the
   second page now takes both files from its own cache in 0 ms.
2. **The tables were read one after another, and the transactions twice.** The Transactions pages had their own
   copy of five tables (`data.snapshot`), read apart from the shared loaders every other page uses. The snapshot
   is now built from those loaders, and `data.backend()` is the loaders' own connection. Then `data.read_ahead`,
   called once someone is known to be signed in (`identity.current`), fetches the eleven tables most pages open
   with together, in threads, into the loaders' memory, before the page asks for them one by one. On FMD Staging:
   1,723 ms one after another, 879 ms together (the transactions are 576 ms of it by themselves: four pages of a
   thousand rows). It runs again after a save and when the loaders' five minutes are up. Never on the sample
   file, whose connection belongs to one thread.
3. **Pages worked the same answers out on every visit.** Home draws ten charts and runs every alert; the
   calendar scores every charge against every event; Charges builds the month; Plan reads a committee's whole
   history; My Committee draws its charts. `memo.kept` keeps such an answer while the data is the same (the
   shared version counter), the day is the same, and for two minutes at most. Each is kept per role and
   committee, so a VP is never shown what was worked out for someone else, and there is a test of that for each.
   On the sample site, warm: Home 350 ms to 10, the calendar 200 to 24, Charges 222 to 7, Plan 65 to 19,
   My Committee 38 to 6. Tests switch the keeping off (`conftest`) except the ones that test it.
4. **The window blanked between pages.** A cross-document view transition (`@view-transition`, in `fmd.css`)
   keeps the old page up until the new one is ready and changes over in 130 ms; not for someone who has asked
   for less motion, and browsers that do not know the rule are unchanged. Seen to run in Chrome.

Also: a tab's page is asked for as the button goes down on it (speculation rules, `conservative`), a tenth of a
second before the click lands. Not on hover: a page fetched on hover could be shown after a save and be one
save out of date. A page fetched ahead does not use up the one-time message (`render.is_prefetch`).

Not done, and why:
- `suggest_links` and `charge_links.build` are slow in themselves (shared code, so the Streamlit app pays too).
  Making them faster is a change to `ais_fmd/domain`, which goes to `staging` in its own PR.
- The first page after the host has let the site go to sleep still waits for Python to start, and for the
  transactions (four requests one after another, in the shared backend).
- All transactions is half a megabyte of page for a full term, most of it the two menus on every row.
- **A second pass, for the four pages the first one left (2026-12-23).** Dues, Treasury, the Planner and All
  transactions still took 250 to 550 ms on the host. Timed against FMD Staging from this machine, warm, before
  and after:

  | Page | Before | After | What it was |
  |---|---|---|---|
  | Treasury | 160 ms | 5 ms | Two refused requests a visit for `budget_buffers`, a table FMD Staging does not have. The shared loader remembers nothing when it raises, so the page asked every time. A table found missing is now remembered for five minutes or until the next save (`data.unless_absent`); a read that fails any other way is asked again at once. |
  | Transactions (all) | 265 ms | 25 ms | Every charge scored against every event for the Event column. Kept by which charges were asked about (`data._suggested`). |
  | Dues | 104 ms | 6 ms | The summary, the checks, the payers table and the chart, kept by semester and the two table orders in the address. The link to the Roster is per person and is never kept. |
  | Planner | 70 ms | 17 ms | The term's own figures and the starting guess, kept by the base term. The projection is still worked out on every visit, since it follows the sliders. |

  On the host after #84 deployed, from Mason's Chrome, each page asked for four times and the last three
  shown: Dues 70 to 80 ms (it was 300), Treasury 65 to 105 (265 to 350), the Planner 115 (245), All
  transactions 125 to 250 (545). Every page of the site now answers in under a quarter of a second once warm.
  The first asking after a deploy, or after the host has let the site sleep, is still about a second for
  the pages that work the most out (Events, Charges, My Committee).

  My Plan was then the slowest page a VP has (210 to 230 ms on the host, 50 to 60 here): two charts and the
  past terms' history on every visit. It is kept by whose page it is, the view, the slider and the term
  being copied from. A refused save, which comes back with what was typed, is never kept and never read
  from what was kept.

  All transactions is still half a megabyte to send for a full term, most of it the two menus on every row.
- What is remembered is remembered per running copy of the site. The host usually runs one; if it ran two, a
  save made on one would reach the other within five minutes (as it already did before this change).

### Planner: what differs from the Streamlit page

- The whole scenario is in the address (`/planner?base=Fall+2026&rate=40&members=150&c5=150`), so it can be
  bookmarked or sent to the President, who can open this page too. Nothing is saved, as on Streamlit.
  "Start again from Fall 2026" clears it.
- **"Adjust every committee" works here.** On Streamlit it has no effect: each committee's own slider is
  drawn at 100% the first time and keeps that, whatever the top slider is moved to (see "Noticed in shared
  code"). Here it sets every committee, and a committee given its own figure under "Adjust individually"
  keeps that one. A committee's box left empty follows the top one, and shows its figure in grey.
- Each slider has a box beside it for the exact figure, as Streamlit's dues and members sliders do. The
  per-committee figures are boxes without a slider.
- Changing a figure redraws only "Projected outcome" and what is under it. Without JavaScript the sliders
  are hidden and a "Show the outcome" button appears.
- Every Change is the two figures beside it, subtracted. Streamlit subtracts first and rounds after, which
  can land a cent away from what the row shows (Net -$993.67 against $7,724.44 showed -$8,718.12 in its
  tile; this page shows -$8,718.11 in both the tile and the table).
- "By committee" has a Total row.
- A figure the page would not offer (a rate past $150, more than 300 members, a percentage past 200) is
  ignored and the page's own starting figure is used.

### My Plan: what differs from the Streamlit page

- **Planned turns into spent on an upload, not at midnight (2026-12-23, Mason).** A past event counts as planned,
  marked "Waiting for transaction log", until a statement is uploaded on a later day than the event
  (`web/statements.py`; the day is campus time). Events > Plan uses the same rule. The Streamlit pages still go
  by the event's date alone.
- **One page since 2027-01-01 (Mason, after the membership VP's notes).** The calendar and the spreadsheet had different
  headings, budget cards and charts. My Plan is now Events > Plan for everyone: one budget card, one set of charts, and a
  Calendar or Spreadsheet switch right above the events (`as=sheet` in the address, which keeps the semester, committee and
  month). `web/plansheet.py` is the sheet, `web/plancharts.py` the charts, `POST /events/plan/sheet` the save. The
  treasurer gets the spreadsheet and the charts too; the President reads both. `/committee/plan` sends a bookmark there.
  A save names the semester it was typed for and is refused (409) if that semester can't be planned, never moved to another.
  What follows describes the page before this where it speaks of a card, `view=` or `show=`.

**Rebuilt 2026-12-23 at Mason's word** (his notes on the preview: costs should come from the events a VP
enters, as a calendar and as "an excel view like what they are used to working with"). The Streamlit page's
category sheet, "Fill in from past spending", the "compared with a typical Spring" slider and the planned vs
last spring chart are not here. What VPs had saved by category (`committee_plan_lines`) stays stored, and the
Streamlit page still reads it; nothing on this page reads or writes it.

- **The plan is the planned events**, the same `planned_events` rows Events > Plan edits. One card sets the
  budget against what is spent and what the events still to come cost.
- **Calendar**: a month at a time, one event per chip. A day opens the planner on a new event, an event opens
  it there. On a phone it is a list of the days that hold something.
- **Spreadsheet**: a form in a real table, one row per event. It is saved whole or not at all: a row that will
  not do brings the form back as it was typed, with the row and the reason. Only rows that changed are
  written. It carries a fingerprint of the plan it was drawn from, so a plan changed in the planner or by the
  treasurer meanwhile is refused (409), never overwritten. An event priced by a list of items shows its total
  and keeps its list.
- **Start, end and location are columns too (2027-01-01, after the membership VP's notes)**, with people expected and the
  note; the list under the calendar shows the same, and the event's form already edited them. They are existing columns
  of `planned_events`, so no database change. Of the three only what was changed is written, and a page left open from
  before they existed cannot clear them. Times are read as 18:30, 6:30 PM or 7pm.
- **Owner, stage and requests, and sending to the calendar (2027-01-01, Mason, from the "My Plan changes" mockup).** An
  event has an owner, one stage (Idea, On calendar, Finalized) and two ticks that go with any stage (room requested,
  marketing requested). They are stored with the event's suggestion and cost items, in the same column
  (`ais_fmd/domain/plan_details.py`), so no database change. The event's form, the list and the spreadsheet all edit
  them, the schedule download fills in Owner and Progress, and a page left open from before they existed leaves them alone.
  `POST /events/plan/send` puts ticked ideas on the calendar; the spreadsheet's Send saves the sheet with it. Both undo.
  An event needs a date first.
- **What the other VPs see of a sent event** is `repo.load_shared_plans`: name, date, times, place, committee and stage.
  Its cost, notes, owner and headcount never leave that function, so no page can show them by mistake. `web/sentplans.py`
  leaves out one already on the club calendar. They are on Events (month, list and a panel, `?plan=<id>`), in grey on the
  other committees' plans, and in the download. Members don't see them: a plan is for officers.
- Rows can be pasted from Excel, Enter goes down a column, and leaving with unsaved rows asks first
  (`static/plansheet.js`). Without JavaScript the form still saves; there are four empty rows each time.
- **The charts are of this plan and this semester**: planned and spent by month, and the plan by kind of event.
- What past terms of the season cost sits in a closed fold on Next semester.
- The address holds the view (`/committee/plan?view=next&show=sheet&month=2027-02`), never the committee, and a
  save says "this" or "next" and the server works out which semester that is.
- **Which view a bare address opens on goes by the date (2026-12-23).** This semester while the term runs, and
  Next semester once its last day has passed. When the next term is set up it becomes this semester instead
  (`freshterm.py`, 2026-12-24).

### Roster: what differs from the Streamlit page

- **Every cell of the sheet is read as text.** Streamlit lets pandas guess, and stores what it guessed: on the
  made-up sheet (19 rows, one of them blank, one a repeat) it saved 18 members where this site saves 17. The
  extra one is a member called "nan nan" made from the blank row, who then counts as unpaid. It also stored each
  UFID as a number ("01123456" became "1123456.0") and an empty email as "nan". Here a blank row is skipped, a
  UFID keeps its zeros and an empty cell stays empty. See "Noticed in shared code".
- **A button reads the file, and the list rides in the page.** As on Import & review: the list that was read is
  a signed field (`web/membership.py`), named for who read it, good for 12 hours. Saving stores that list and
  nothing else the browser sends; the semester it was read for is checked again.
- **`.xls` is not offered** (nothing installed can read it; see below). CSV and `.xlsx` are. The most is 1 MB
  and 2,000 names.
- **The six lists are six addresses** (`?view=likely`), each sorted by a click on a heading, on the server. The
  payment lists end in a Total row. The search narrows the rows on the page, so a name never reaches an address.
- **Confirming a likely match** posts the member and the spelling the page showed. The site works the match out
  again and stores its own spelling; if the roster or the payments changed in between, nothing is saved and the
  page says so (409).
- **The two downloads are addresses** (`/dues/roster/unpaid.csv`, `/dues/roster/claims.csv`), named as
  Streamlit names them. A cell that starts with `=`, `+`, `-` or `@` is written with a leading apostrophe, so a
  spreadsheet shows it as text.
- **The President** may read a sheet and sees what it holds, with no way to save; the lists and downloads are
  there, the Confirm buttons are not. Streamlit showed the buttons greyed out.

### Dues: what differs from the Streamlit page

- The semester and each table's order live in the address (`/dues?semester=Fall+2026&payers=payer`).
- "Who has paid" and "Payments to check" sort by a click on a column heading, on the server (`web/tables.py`),
  and end in a Total row. "Payment amounts" has a Total row too.
- "Search members" narrows the rows already on the page instead of asking the server, so a member's name never
  lands in an address or a log. The Total row follows what is shown.
- Below 1100px the semesters table sits above its chart. Beside it, as in Streamlit, the last columns were cut off.
- On a phone each row is a short card, and the headings that sort sit above the cards as a row of "Sort by"
  links (every sorted table on the site does this).
- The sample data has no roster and no dues prices, so those two parts show their empty states until a roster is
  uploaded and prices are set (both phase 2). To compare them, a made-up roster and prices were put into the local
  sample database only. "Reset & reseed data" removes the prices; the roster stays until another is saved over it
  (see "Noticed in shared code").

Not compared in a browser: a Member (as for Home; covered by the tests).

`app.py` and `ais_fmd/nav.py` decide which pages each role sees. Read them before building navigation.
