# The web rewrite: moving off Streamlit

Status: started 2026-12-10. Owner: Mason (treasurer). The work is done by Claude.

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
- Anything that changes `ais_fmd/` (shared code) goes to `staging` first, through its own PR, because it also
  changes the live Streamlit app. `web/` changes never affect the Streamlit app.
- The new site reads **FMD Staging** (`fwvrnluxkechvhitsgyu`) until cutover, never live. The guard in
  `web/data.py` refuses any other Supabase project, like the prototypes' guard did.
- Hosting: decide in phase 0 with Mason, on a free plan owned by the treasury Google account, and check the
  plan's current terms first. Candidates: Vercel (FastAPI runs as a Python function, a preview per branch;
  the Hobby plan is for non-commercial use), Google Cloud Run (free monthly allowance, needs a billing account),
  Render (free, but sleeps after 15 minutes idle and is slow to wake). Prefer one where a branch deploy can read
  FMD Staging and the production deploy reads live, so staging needs no second setup.

## Phases

0. **Foundation.** `web/` app skeleton, layout and navigation, design tokens from `ais_fmd/ui/theme.py`, a
   request-scoped identity and role gate, Google sign-in plus the shared treasury password (the same two paths
   as `auth.login_gate`), the staging guard, a test client in pytest, and a host. Deploy a preview that reads
   FMD Staging.
1. **Read-only pages:** Home, Dues, Transactions (list), My Committee, Reports, Alerts & Data Quality,
   Reconciliation, Audit log, Runbook.
2. **Pages that write:** the Transactions review and confirm flow, Review Queue, Import Statement, Dues checks,
   Roster, Officer Access, Settings, Treasury, My Plan, Planner.
3. **Events hub:** Calendar, Plan (the prototype's planner is the starting point), Charges (the charge map).
4. **Assistant.**
5. **Parity check and cutover** (below).

Each page is done when it does everything its Streamlit page does, for every role (Member, Officer/VP,
President, Treasurer), with tests, and Mason has looked at it.

## Rules that do not change

Everything in `CLAUDE.md` applies. In particular:

- The new site never writes to live before cutover, and stored categorizations on live
  (`transactions.budget_category`, `purpose`) are never overwritten.
- Backend schema changes go to live only through `scripts/prod/supabase_push.py`, with Mason's yes for that push.
- Never handle the database password or the service keys. Mason pastes secrets into the host himself.
- A VP sees only their own committee. Scope is enforced on the server (`auth` + the backend's
  `allowed_committee_ids`), never by hiding a control.

## Cutover checklist

- [ ] Every page in the parity table below is checked by Mason.
- [ ] The full test suite passes, old and new.
- [ ] A week of the treasurer and two VPs using the new site on FMD Staging.
- [ ] Production secrets on the host, pointing at live. Google OAuth redirect URI for the new domain added to
      the FMD1 project's OAuth client.
- [ ] Switch the link the officers use. Keep aisfmd.streamlit.app running, read-only if possible, for two weeks.
- [ ] Retire the Streamlit apps and delete `app.py`, `ais_fmd/views`, `ais_fmd/ui` and `.streamlit/`.

## Parity table

| Streamlit page (tabs inside it) | Who sees it | New route | Status |
|---|---|---|---|
| Home (`Home.py`; the old `Dashboard.py` merged into it) | Everyone | `/` | |
| Dues (`DuesHub`: `Dues`, `Roster`) | Everyone | `/dues` | |
| Transactions (`TransactionsHub`: `ImportStatement` for the treasurer, `Transactions`, `ReviewQueue` for the treasurer) | Everyone | `/transactions` | |
| Events (`EventsHub`: `Events` = Calendar, `EventPlan` = Plan, `EventCharges` = Charges) | Everyone | `/events` | |
| Planner (`Planner`) | Treasurer | `/planner` | |
| Assistant (`AssistantHub`: `Assistant`, `Runbook` = Help) | Everyone | `/assistant` | |
| My Committee (`Officer`) | Officers | `/committee` | |
| A VP's own navigation (`nav.py`: `MyTransactions`, `MyPlan`) | Officers | `/committee/transactions`, `/committee/plan` | |
| Treasury (`Treasury`) | Treasurer | `/treasury` | |
| Alerts & Data Quality (`AlertsHub`: `DataQuality`, `Reports`), from the profile menu | Everyone | `/alerts` | |
| Reconciliation (`Reconciliation`), from the profile menu | Everyone | `/reconciliation` | |
| Settings (`SettingsHub`: `OfficerAccess`, `AuditLog`), from the profile menu | Treasurer | `/settings` | |
| Reimbursements (`Reimbursements`) | Deferred in the MVP, not in the menu | | |

`app.py` and `ais_fmd/nav.py` decide which pages each role sees. Read them before building navigation.
