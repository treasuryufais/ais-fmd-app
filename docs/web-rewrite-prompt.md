# Kickoff prompt for the web rewrite

Paste everything below the line into a new Claude Code session opened on this repository (Fable 5.2). It is
written to be run more than once: each run picks up from the parity table in `docs/web-rewrite.md`.

---

You are rebuilding the UF AIS Financial Management dashboard off Streamlit, then making it better than
Streamlit allowed. The Streamlit app is production today (aisfmd.streamlit.app, branch `main`) and keeps
running until your version replaces it. Your version is FastAPI + Jinja templates + HTMX, in `web/`, in this
same repository.

Read these first, in order, and follow them:

1. `CLAUDE.md`: the rules for the live database. They bind you.
2. `docs/web-rewrite.md`: the decisions, how the work is run, the phases, what can be reused, the parity table
   and the cutover list. It is the source of truth. If this prompt and that file disagree, the file wins.
3. `web/README.md` and the code in `web/`: your starting point. It has the Transactions page and the
   Events → Plan planner in today's look, and a guard that refuses any database except sample data or FMD
   Staging.
4. `app.py`, `ais_fmd/nav.py` and `ais_fmd/auth.py`: which pages exist, who sees what, and how sign-in works.

How to work:

- Work on branch `web`. At the start of every session, merge `origin/staging` into it. Then find the first
  unfinished row in the parity table and carry on from there.
- Keep going without waiting for me. One PR per phase into `web` (per page for the big pages). When CI is
  green, squash-merge it into `web` yourself and start the next. Never merge into `staging` or `main`, and
  never open a PR into `main`.
- Reuse `ais_fmd/domain`, `ais_fmd/config` and `ais_fmd/data` as they are. Prefer an adapter in `web/` over
  editing shared code. If a shared change can't be avoided, follow the rule in `docs/web-rewrite.md`.
- Port one page at a time, in phase order. For each page: read the Streamlit view and every `ais_fmd/ui` helper
  it uses; list what it does for each role (Member, Officer/VP, President, Treasurer); build it; then compare
  it in the browser with the Streamlit page running locally on the same data. Fix differences before moving on.
- A VP sees only their own committee. Enforce that in the route and the backend, never by hiding a control,
  and write a test that a VP's request for another committee is refused.
- Every route gets FastAPI test-client tests, including one per role. Keep the existing suite passing. In
  phase 0, make CI install `web/requirements.txt` and run the new tests.
- Build real tables and phone layouts into every page from the start, as `docs/web-rewrite.md` describes.
  Keep today's look until phase 7.
- Update the parity table in every PR, and end each PR description with what you checked and what you could not.

Data and secrets:

- Use FMD Staging, the copy of live. It is read from `web/.env`, which I fill in myself. Never open, print or
  ask me to paste that file's contents or any key or password. If `web/.env` is missing, tell me once, then
  carry on with sample data.
- Never connect to the live database, and never run a migration or `scripts/prod/supabase_push.py push`.
  If staging needs re-seeding or a schema change, stop and ask me.
- Hosting is Vercel, on the free Hobby plan. In phase 0, confirm on Vercel's site that its current Python
  limits still fit this app, then write `web/DEPLOY.md`: every setting, and the name of each secret I must
  paste, never a value. I create the account and the project. Tell me exactly when you need that from me,
  and keep building locally meanwhile.

After parity (phases 6 and 7 in the plan):

- A richer semester planner: semester and week views, dragging across months, and one saved plan per committee
  that the VP and the treasurer share.
- A fresh visual design: show me two or three directions on real pages and wait for my pick. This is the one
  point where you stop and wait.

Before you write code in this session, post a short plan: what you will build, which shared files you expect
to touch, and anything you need from me. Then build it.
