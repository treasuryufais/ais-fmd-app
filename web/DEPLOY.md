# Deploying the new site to Vercel

For Mason. Everything here is a setting or the **name** of a secret. No value of any key or password belongs in
this file, in a PR, or in a chat with Claude. You paste those yourself.

Staging has been up at `https://ais-fmd-staging.vercel.app` since 2026-12-22 (steps 1 to 5 below). Production
is "[Going to production](#going-to-production)", written 2026-12-23 and not run yet.

## What was checked on Vercel's site (2026-12-21)

| Question | Answer on the Hobby plan | Fits? |
|---|---|---|
| Python versions | 3.12 (default), 3.13, 3.14, 3.15. Chosen by `web/.python-version` (3.13) | Yes |
| FastAPI | Detected from `fastapi` in `requirements.txt`; the entry point is `app` in `app.py` at the project root | Yes, with Root Directory `web` |
| Bundle size | 500 MB uncompressed for Python | Yes. `web/requirements.txt` leaves Streamlit out to stay far under it |
| Time per request | 300 seconds | Yes |
| Memory | 2 GB, 1 vCPU | Yes |
| Request and response size | 4.5 MB each | Yes. A statement upload is well under 1 MB; tables are paged |
| Included use per month | 1,000,000 function calls, 4 CPU-hours, 100 GB transfer | Yes, for about ten officers |
| Deployments | 100 a day, one building at a time | Yes |
| Environment variables | Set per environment (Production, Preview), and per branch within Preview | Yes: staging keys go on Preview only |
| **Connecting the GitHub repository** | **Not possible.** Hobby cannot connect a repository owned by a GitHub organization, and `treasuryufais` is one | **No. See below** |
| Who can open a preview | New projects have Vercel Authentication on: only your own Vercel login can open a preview address | Fine for your look. It has to change before two VPs try it (cutover list) |

Sources: vercel.com/docs/functions/runtimes/python, /docs/frameworks/backend/fastapi,
/docs/functions/limitations, /docs/plans/hobby, /docs/limits, /docs/builds/configure-a-build,
/docs/deployment-protection, /docs/environment-variables, /docs/git/external-pipelines.

### The repository cannot be connected, so GitHub deploys it instead

Vercel's limits page: a Hobby project cannot be connected to a Git repository owned by a Git organization.
The three ways round it:

1. **Deploy from GitHub Actions with a Vercel token (what this file sets up).** Free. A push to `web` runs
   `.github/workflows/web-preview.yml`, which uploads the repository and has Vercel build a preview. Vercel
   documents deploying from GitHub Actions without a Git connection. The cost is three more secrets in GitHub,
   and that the preview address is read from the workflow's summary instead of appearing on the PR.
2. Move the repository to a personal GitHub account. Free, but it changes the repository's address for
   Streamlit Community Cloud and everyone's clones.
3. Pay for a Vercel Pro team, which can connect organization repositories. (Its price was not checked.)

If you would rather have 2 or 3, say so and the workflow goes away.

## What you do, once

### 1. The account and the project

1. Create the Vercel account with the treasury Google account, on the Hobby plan.
2. Add New > Project. Do not import from GitHub (it will refuse the organization). Create an empty project
   instead: the simplest way is the CLI on your own machine, from the repository root:

   ```bash
   npx vercel@latest link
   ```

   Answer: your account as the scope, "link to existing project?" no, name `ais-fmd`, directory `./`.
   This writes `.vercel/project.json` (git ignores it). It holds two IDs you need in step 3.
3. In the project's Settings:

   | Where | Setting | Value |
   |---|---|---|
   | Build and Deployment | Root Directory | `web` |
   | Build and Deployment | Include files outside the root directory in the Build Step | On (the default) |
   | Build and Deployment | Framework Preset | FastAPI (or "Other" if it is not offered; `web/vercel.json` carries the rest) |
   | Build and Deployment | Build Command, Output Directory, Install Command | Leave empty. `web/vercel.json` sets the build command |
   | Environment Variables | Enable access to System Environment Variables | On. The site uses `VERCEL` to mark its cookie HTTPS-only |
   | Deployment Protection | Vercel Authentication | Leave on (Standard Protection) for now |

### 2. Environment variables on Vercel

Settings > Environment Variables. Tick **Preview only** for every one of these. Production gets none until
cutover; with none, the production address shows a "not configured" page and reads no data.

| Name | What it is | Secret? |
|---|---|---|
| `AIS_FMD_ENV` | The word `production`. It means "use Supabase, require sign-in", not "live" | No |
| `SUPABASE_URL` | FMD Staging's URL, the one already in `web/.env.example`. The site refuses to start on any other project | No |
| `SUPABASE_SERVICE_KEY` | FMD Staging's secret key (Supabase > FMD Staging > Project Settings > API Keys) | **Yes** |
| `WEB_SESSION_SECRET` | Signs the sign-in cookie, and a statement between its upload and its save. Any random text of 32 characters or more, made by you (below). Changing it signs everyone out and makes any half-imported statement need reading again | **Yes** |
| `TREASURY_PASSWORD` | The password for the treasury sign-in on this site. Choose a new one; do not reuse the live app's | **Yes** |
| `TREASURY_OPERATOR_EMAIL` | Optional. The name written in the audit log for password sign-ins. Defaults to `treasurer` | No |
| `AIS_FMD_LLM_ENABLED` | `0`. The model stays off on staging | No |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Later, for Google sign-in (step 5). Without them the site offers the password only | Secret: **yes** for the second |

Mark the secret ones "Sensitive" when adding them. To make a cookie secret, run this yourself and paste the
output straight into Vercel:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

FMD Staging is a copy of live, with real names and amounts. The preview is only as private as its sign-in, so
`TREASURY_PASSWORD` should be long.

### 3. Secrets on GitHub

Repository > Settings > Secrets and variables > Actions.

| Kind | Name | Where the value comes from |
|---|---|---|
| Secret | `VERCEL_TOKEN` | Vercel > Account Settings > Tokens > Create. Scope it to your account; give it an expiry |
| Secret | `VERCEL_ORG_ID` | `orgId` in `.vercel/project.json` from step 1 |
| Secret | `VERCEL_PROJECT_ID` | `projectId` in the same file |
| Variable | `VERCEL_PREVIEW` | The word `on`. This is the switch: until it is set, the workflow does nothing |

### 4. The first deploy

GitHub shows the "Run workflow" button only for workflows on the default branch, and this one lives on `web`,
so start it from a terminal: `gh workflow run "web preview" --repo treasuryufais/ais-fmd-app --ref web`.
After that, every push to `web` deploys by itself.

Each deploy gets its own address, shown in the run's summary. The workflow also points one fixed address,
`https://ais-fmd-staging.vercel.app`, at the newest deploy: bookmark that one. The name is set in
`.github/workflows/web-preview.yml` (`PREVIEW_ALIAS`).

If the build stops with "The pattern "app.py" defined in `functions` doesn't match any Serverless Functions",
the project's Framework Preset is "Other": set it to FastAPI (Settings > Build and Deployment).

Vercel treats the very first deployment of a new project as production, whatever is asked for. That is harmless
here: production has no variables, so that first address shows "This site is not configured yet". Run the
workflow a second time and you get a real preview, which reads FMD Staging and asks you to sign in.

Then tell Claude: "the Vercel preview is up", and whether the page loaded. Claude does not need the address,
the token or any value.

### 5. Google sign-in on the preview (can wait)

Google only sends people back to addresses listed in the OAuth client, and a preview address changes with
every deploy. The fixed address above is what makes it possible before cutover. In the FMD1 Google Cloud
project's OAuth client, add the redirect URI `https://ais-fmd-staging.vercel.app/auth/google/callback`
(production has a client of its own, see "Going to production"), and add `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` on Vercel.
Until then the preview signs in with the treasury password.

## Going to production

Written 2026-12-23, after Mason's go-ahead to cut over during the winter break. The shape:

| | Production | Staging |
|---|---|---|
| Address | `https://aisfmd.vercel.app` (if the name is free) | `https://ais-fmd-staging.vercel.app` |
| Who | Treasurer, President, VPs (each VP their own committee) | Mason, and anyone trying things out |
| Database | Live ("FMD Database") | FMD Staging, scrambled after cutover |
| Branch | `main` | `web`, renamed `staging` in step D |
| Deployed by | `.github/workflows/web-production.yml` | `.github/workflows/web-preview.yml` |

It is one Vercel project with two environments, so there is no second account, project or token. Real plans and
budget requests are made on production. Staging is for practice and for trying a change before it ships.

The site reads live only when two things agree: Vercel itself says the deployment is `production`, and the
variable `AIS_FMD_DATA` says `live`. A preview deployment or a laptop can have the live key pasted into it by
mistake and still be refused (`web/data.py`, `_guard`; tests in `web/tests/test_boot.py`).

Do the steps in this order. Each one is safe to stop after.

### A. A backup of live, and the one table it is missing

In your own terminal, once (Claude never runs these two, and never sees the database password):

```bash
supabase login
```

```bash
supabase link --project-ref tcdzceodgsftvfdczjpt
```

Open Docker Desktop (the backup needs it). Then, from a checkout of `web`, which is where the migration file is:

```bash
.venv/bin/python scripts/prod/supabase_push.py backup
```

```bash
.venv/bin/python scripts/prod/supabase_push.py status
```

**Done 2026-12-23.** `push` added `budget_buffers`, Mason checked the live app, and `confirm-safe` made
`2026-12-23-161823-after-budget_buffers` the known-good backup. Getting there took three fixes, all in the
repository: live's migration history held twelve versions with no local file, the script did not read the stream
the CLI lists pending files on, and it hid the CLI's own question from the terminal (`supabase/README.md`).

What live has, read from that backup's `schema.sql` (table and column names only): every table and column the
new site needs from migrations 001 to 019, and now `budget_buffers`. It lacks `receipts`, `reimbursements` and
`merchants.committee_counts`, as FMD Staging does; the site treats all three as optional.

FMD Staging is missing the same table. It gets it when staging is re-copied from live in step E.

### B. The corrections made on staging on 2026-12-22

They exist only in FMD Staging and are lost when it is re-copied, so they go to live first. Do them on the new
production site once it is up (after D): it runs the code that made them on staging.

1. Import the same `Checking_12.csv` (Wells Fargo). On staging it added 131 rows, none repeating an older one.
2. Unlock SP25. Set the two 2025-04-14 payments that have no category (-$600.00 and -$1,100.00) to Formal.
   Three rows were deleted on staging as duplicates (-$1,100.00, -$600.00, -$6.45; Mason, 2026-12-23). No page
   can delete a transaction, so on live Mason deletes them in Supabase's table editor, after looking at the
   three together with Claude. Lock SP25 again.
3. The seven event links made by hand and flags 1 to 5, if you want them on live too.

### C. The production environment on Vercel

1. **Variables.** Settings > Environment Variables. Add each of these with **Production only** ticked. The
   staging ones stay as they are, on Preview only.

   | Name | Value | Secret? |
   |---|---|---|
   | `AIS_FMD_ENV` | `production` | No |
   | `AIS_FMD_DATA` | `live`. Production only, never Preview. This is the word that allows the live books | No |
   | `SUPABASE_URL` | `https://tcdzceodgsftvfdczjpt.supabase.co` | No |
   | `SUPABASE_SERVICE_KEY` | Live's secret key (Supabase > FMD Database > Project Settings > API Keys) | **Yes** |
   | `WEB_SESSION_SECRET` | A new one, made the same way as staging's. Not the same value | **Yes** |
   | `TREASURY_PASSWORD` | A new one for this site | **Yes** |
   | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | From production's own OAuth client (step 3) | Second: **yes** |
   | `AIS_FMD_LLM_ENABLED` | `0` | No |

2. **The address.** Settings > Domains > Add `aisfmd.vercel.app`, assigned to Production. If Vercel says the
   name is taken, pick another and use it in the next step.
3. **Google sign-in.** In the FMD1 Google Cloud project, APIs & Services > Credentials, create a third OAuth
   client: type "Web application", name `FMD new site (production)`, redirect URI
   `https://aisfmd.vercel.app/auth/google/callback`. Copy its ID and secret into the two variables above before
   closing the box, since Google may not show the secret again. Leave the two existing clients alone: one signs
   people in to the live Streamlit app, the other to staging.
4. **Who can sign in.** Production checks live's officer list (Settings > Officer Access), so the new VPs need
   to be on it with their `@ufais.org` address and committee.
5. **The switch.** GitHub > Settings > Secrets and variables > Actions > Variables: add `VERCEL_PRODUCTION`
   with the value `on`. Nothing deploys to production until step D puts the workflow on `main`.

Vercel's Standard Protection covers preview addresses only. The production address is open to the internet and
is as private as its sign-in, the same as the Streamlit app today.

### D. `web` becomes `staging`, and the first production deploy

`web` already holds every commit on `staging` (checked 2026-12-23: 0 missing), so this is a rename with nothing
to merge.

1. Close PR #30 (`staging` to `main`). Its ten commits ship with the PR in step 5.
2. GitHub > Branches: rename `staging` to `streamlit-staging`. It stays as a record and deploys nothing once
   the Streamlit staging app is gone.
3. Rename `web` to `staging`. GitHub moves open PRs and the branch's protection rule with the name.
4. Streamlit Community Cloud: delete the `aisfmd-staging` app. Leave `aisfmd` (live) running.
5. Open a PR from `staging` to `main` and merge it. That one merge updates the live Streamlit app with what
   PR #30 held, and makes the first production deploy of the new site.
6. On your computer:

   ```bash
   git fetch --prune origin && git branch -m web staging && git branch -u origin/staging staging
   ```

**Two things live does not have yet**, seen in the backup of 2026-12-23. Add them on production before a VP gets
the link:

- **The Spring 2027 term.** Treasury > Terms > Add. Live has 9 terms, staging 10.
- **The events calendar.** Live has no events and no charge links. Events > Calendar > sync the 2025-2026 and
  2026-2027 schedule files, the ones used on staging. Without past events, Events > Plan has nothing to suggest from.

Then tell Claude it is up. Claude opens the production address, signs in as you allow, and compares its
figures with the Streamlit app's on the same live data before any VP is sent the link.

### E. After it is up

- **Staging gets scrambled.** `seed-staging` does it: it dumps live, replaces names and amounts on your computer,
  and loads only the result (`supabase/README.md`, "What the scramble does"). Reset FMD Staging's database first,
  in the Supabase dashboard. Do this after B and after the events calendar is on production: the re-copy replaces
  everything on staging, including the 205 events and 96 charge links that are only there today.
- **Checking numbers against real data** is done by Claude on your say-so, read-only, or by opening production.
  Staging never holds a live key.
- **Streamlit live** stays up for a few weeks as the fallback. Both sites read and write the same database, so
  there is nothing to move when it is switched off.
- **`CLAUDE.md`** still says the new site never reads live. Change that section when production is up.

### Turning production off

Set `VERCEL_PRODUCTION` to anything but `on` to stop deploys. To take the site itself down, remove
`AIS_FMD_DATA` from the Production variables and redeploy: it then refuses to start. The Streamlit app is
untouched by either.

## When Claude needs you

- **Now:** nothing. The site is being built locally on sample data.
- **`web/.env`:** whenever you want the local site on FMD Staging instead of sample data. Copy
  `web/.env.example`, paste the staging key, restart the server.
- **This file, steps 1 to 4:** any time. It is not blocking the page-by-page work. It is needed before you can
  look at pages without running anything, and before phase 5's check on staging.

## Where the function runs

Every page asks the database several things, so the distance between the two is paid several times a page.
On Vercel: the project > Settings > Functions > Function Region. On Supabase: Project Settings > General shows
the project's region. Pick the Vercel region nearest it (for a Supabase project in "East US (North Virginia)"
that is "Washington, D.C., USA (iad1)", which is also Vercel's default). I cannot see either setting, so this is
one to look at once.

## What has not been checked

No account existed, so none of this has run. In order of how likely it is to need a fix:

1. **Whether Vercel runs the build command.** The package `ais_fmd` lives outside `web/`. `web/build.py`
   copies it in during the build, and `vercel.json` runs that as the build command. Vercel's docs do not say
   whether a build command runs for the FastAPI preset. If the first preview fails with
   `No module named 'ais_fmd'`, send Claude that line; the fallback is a `pyproject.toml` build script, which
   the docs do describe. What the build produces was checked here (2026-12-22): a copy of `web/` with nothing
   outside it, built with `build.py`, served all 22 pages on sample data with only the packages in
   `web/requirements.txt` available, and never loaded Streamlit or a Streamlit page.
2. **Whether the CLI upload from the repository root honours Root Directory `web`.** The docs say to run the
   CLI from the repository root for this layout but do not spell out the upload.
3. **The "FastAPI" framework preset's exact name** in the dashboard.
4. **Whether the Hobby plan's terms allow a student organization's internal tool.** Read 2026-12-22. The
   terms of service (section 4) limit Hobby to "personal or non-commercial use" and define neither word. The
   plan and fair-use pages add nothing, and none of the three says Hobby is for one person only. A club's
   internal tool that earns nothing reads as non-commercial, so this looks allowed, but it is a reading and
   not Vercel's word. The acceptable use policy was not read. If you want it certain before cutover, ask
   Vercel support that one question.

## What the site does to stay safe on the host

- `web/data.py` refuses to start on any Supabase project but FMD Staging, and reads live only on the production
  deployment that has also been told `AIS_FMD_DATA=live` ("Going to production" above). Anywhere else a live URL
  stops the site before it reads a row.
- With no variables (production before cutover, or a preview with a missing one), it resolves to sample mode,
  and sample mode is refused on any host: nobody is handed a Treasurer session by a missing setting.
- With no `WEB_SESSION_SECRET` or no `TREASURY_PASSWORD`, sign-in says "not configured" and lets nobody in.
- Ten wrong passwords from one address lock that address out for 15 minutes.
- The sign-in cookie is signed, HTTPS-only on the host, and expires after 12 hours.
- Someone who signed in with Google is checked against the access list again on each request (at most once a
  minute), so removing them under Settings > Officer Access signs them out within a minute, not in 12 hours.
