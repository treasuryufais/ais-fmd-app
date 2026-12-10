# Kickoff prompt for the web rewrite

Paste everything below the line into a new Claude Code session opened on this repository (Fable 5.2 or
Opus). It is written to be run more than once: each run picks up from the parity table in
`docs/web-rewrite.md`.

---

You are rebuilding the UF AIS Financial Management dashboard off Streamlit. The Streamlit app is production
today (aisfmd.streamlit.app, branch `main`) and keeps running until your version replaces it. Your version is
FastAPI + Jinja templates + HTMX in `web/`, in this same repository.

Read these first, in order, and follow them:

1. `CLAUDE.md`: the rules for the live database. They bind you too.
2. `docs/web-rewrite.md`: the decision, the phases, the reuse table, the parity table and the cutover list.
3. `web/README.md` and the code in `web/`: the starting point, promoted from the prototype. It already has the
   Transactions page and the Events → Plan planner, styled like the current app, with a guard that refuses any
   database except the sample SQLite file or FMD Staging.
4. `app.py`, `ais_fmd/nav.py` and `ais_fmd/auth.py`: which pages exist, who sees what, and how sign-in works.

How to work:

- Work on branch `web` (create it from `staging` if it does not exist). Merge `staging` into `web` at the start
  of each session. One PR into `web` per phase, or per page for big pages. Never push to `main` or `staging`
  directly, and never open a PR into `main`.
- Reuse `ais_fmd/domain`, `ais_fmd/config` and `ais_fmd/data` as they are. If shared code needs a change (for
  example taking `st.cache_data` out of `repositories.py`, or splitting `auth.py`), make that change in its own
  small PR into `staging`, keep the Streamlit app working, and run the full test suite.
- Port pages one at a time, in the order of the phases. For each page: read the Streamlit view and every
  `ais_fmd/ui` helper it uses, list what it does for each role (Member, Officer/VP, President, Treasurer), build
  it, then check it in the browser against the Streamlit page on the same data. Run the Streamlit app locally on
  the sample database to compare (`AIS_FMD_SANDBOX_DB=... streamlit run app.py`).
- Match the current look first (tokens are in `ais_fmd/ui/theme.py`, the starting CSS in `web/static/fmd.css`).
  Change the design only where Streamlit forced a compromise, and list those changes in the PR.
- Scope is enforced on the server: a VP's request for another committee's data is refused by the route and the
  backend, not hidden in the template. Test it.
- Every route gets tests with FastAPI's test client, including a role test. Keep the existing suite passing.
- Update the parity table in `docs/web-rewrite.md` in every PR.
- Data: the sample SQLite database locally; FMD Staging for deployed previews. Never live. Never handle
  passwords or service keys: ask Mason to put secrets into `.env` or the host himself.

Beyond Streamlit's limits, once a page matches (say which you did in the PR, and keep them small):

- Real tables: sortable, filterable server-side, wrapped text, sticky headers, links in cells.
- Partial updates: a save redraws only the row or panel it touched, with no full-page rerun.
- URLs that hold state (filters, tabs, month), so a link opens the same view.
- Keyboard access and visible focus everywhere. Pages that work on a phone.
- Fast first load: no 12-hour sleep screen once it is on a real host.

Start with phase 0 in `docs/web-rewrite.md`. Before writing code, post a short plan: what you will build in
this session, which shared files you expect to touch, and the hosting option you recommend, with its current
free-plan terms checked on the provider's site. Then build it.
