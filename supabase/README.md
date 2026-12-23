# `supabase/`: pushing backend changes to live

Merging to `main` deploys the app (aisfmd.streamlit.app). A migration in
`supabase/migrations/` goes to the live database ("FMD Database",
`tcdzceodgsftvfdczjpt`) only when someone runs
`scripts/prod/supabase_push.py push`. That script refuses to run until it has a
verified backup and a typed confirmation.

## What is in `migrations/`, and why most of 001–019 are not

Checked against live on 2026-12-23, the first time `status` was run against it.

**Twelve files that live's own migration history holds.** Between 2026-10-19 and 2026-11-03 these were applied
through a tool that records history: 001, 003, 005, 006, 007, 008, 009, 010, 012, 013 (profiles),
013 (model runs) and 014. The CLI refuses even a dry run unless every version in that history has a local
file ("Remote migration versions not found in local migrations directory"), so they were fetched with
`supabase migration fetch --remote` and committed under the timestamps live gave them. Each is the same SQL as
the file of the same name in `ais_fmd/data/migrations/`. Because they are in the history, `db push` never runs
them again. Do not rename or delete them, and never run the `supabase migration repair` the CLI suggests.

**New migrations**, which are the only files `db push` can ever run. Today that is
`20261222180000_budget_buffers.sql`.

**Not here: the rest of 001–019**, which were applied by hand in the Supabase SQL editor and so are in no
history. If one of those files were added, the next push would run it again.

- **017 (seven committees) has deliberately not been run.** It rewrites stored transactions, and that needs
  the treasurer's say-so. When it is approved, copy it here under a new timestamped name. It is then pushed
  like any other migration and caught by the categorization check below.
- 011, 015, 016, 018 and 019 are on live: every table and column they create is in live's schema.
- 002 and 004 are **not fully on live**. Live has no `receipts` or `reimbursements` table (002) and no
  `merchants.committee_counts` column (004). FMD Staging is the same. Both apps already treat those as
  optional, so nothing is broken, but the features behind them cannot be switched on until they are pushed.

`ais_fmd/data/migrations/` stays as the record of all of them. `tests/test_supabase_push.py` pins the twelve
names and fails if a hand-applied file that live's history does not hold turns up here.

## One-time setup (Mason, in your own terminal)

```bash
brew upgrade supabase
```

```bash
supabase login
```

```bash
supabase link --project-ref tcdzceodgsftvfdczjpt
```

`link` no longer asks for the database password (CLI 3.x). The script asks for it, hidden, each time it reaches live; type it there, never in a chat. `link` still
writes `supabase/.temp/` (gitignored). `supabase db dump`, which the backups
use, needs Docker Desktop running.

## Staging

FMD Staging (`fwvrnluxkechvhitsgyu`) is the practice database the staging
site reads. The `staging` branch deploys there. Check a change on
staging first, then open a PR from `staging` to `main` to ship it.

To refresh staging with a fresh, scrambled copy of live (needs the live link above,
Docker running, and `psql`):

```bash
brew install libpq
```

```bash
.venv/bin/python scripts/prod/supabase_push.py seed-staging
```

It asks for FMD Staging's connection string: in the dashboard, open FMD Staging
→ **Connect** → **Session pooler**, copy the string, and put staging's database
password in place of `[YOUR-DATABASE-PASSWORD]`. What you paste stays hidden. The script
refuses a string that names the live project, and it loads the copy in one
transaction, so a failure leaves staging as it was. A fresh project is the
easy case: to reload over an existing copy, reset staging's database first
(dashboard → Database settings → reset) or the load stops at the first table
that already exists.

### What the scramble does

Live's rows are changed on your computer before anything is sent, by
`scripts/prod/scramble_staging.py`. There is no option to load the real ones.

- **People** get one made-up name each, the same everywhere, so paid and unpaid
  still add up. Emails, UFIDs and notes go.
- **Amounts** move by up to about 14%, by the same factor for one merchant, so a
  coffee tab stays a coffee tab. Dues keep their price and transfers still cancel.
- **Bank text** is rebuilt: a card purchase keeps its merchant, everything else
  becomes a plain phrase. Many older rows read "Food & Drink (money out)".
- **Kept real:** committees, event names, budgets, dues prices, and Officer
  Access (names, emails and roles of who can sign in, on the Treasurer's Settings page).
- **Not copied:** sign-in accounts and sessions, statement balances, the merchant
  memory, and the old `stagingtransactions` table.

Committee totals stay near the real ones. The scramble hides who paid and what
each charge was; it does not hide roughly what a committee spends.

Every column has a written decision in `POLICY` in that file. A migration that
adds a column needs a line there, or `seed-staging` refuses and says which column.

Two ways real data can still get in afterwards: importing a real bank statement
on the staging site, or typing a real name into a note. Use the re-copy to clear it.

Until the first scrambled re-copy has been run, staging still holds real names
and amounts. Restrict it to E-board viewers until then.

## Making a backend change

1. Run `supabase migration new <snake_case_name>` and write the SQL. Keep the
   SQLite schema in `ais_fmd/data/sqlite_backend.py` in step, and add tests.
2. Open a PR. The migration ships with the code that needs it.
3. Before merging, check what would run:

   ```bash
   .venv/bin/python scripts/prod/supabase_push.py status
   ```

4. Then push. This takes the before-backup, asks you to type
   `push tcdzceodgsftvfdczjpt`, pushes, and checks that nothing is still
   pending:

   ```bash
   .venv/bin/python scripts/prod/supabase_push.py push
   ```

5. Merge the PR, check the live app, then make the new state the known-good
   backup:

   ```bash
   .venv/bin/python scripts/prod/supabase_push.py confirm-safe
   ```

## What the script refuses

- A checkout linked to any project other than `tcdzceodgsftvfdczjpt`.
- A migration that sets `transactions.budget_category` or `purpose`, unless
  `--treasurer-approved` is passed. Stored categorizations are the record.
- A push without a verified backup. `data.sql` must contain transaction rows.
- A second push while the previous one is waiting for `confirm-safe`.
- A destructive migration (DROP, TRUNCATE, DELETE, a retyped column, RLS turned
  off, a grant to `anon`/`authenticated`) unless the confirmation ends in
  `destructive`.

## Backups

Backups go to `supabase-backups/`, next to the repo folder. That is the folder
the 2026-12-05 pre-migration backup is already in. Override it with
`AIS_FMD_BACKUP_DIR`.

- Each push leaves a `…-before-…` folder.
- `confirm-safe` adds an `…-after-…` folder and writes its name to
  `supabase-backups/LATEST`.
- Nothing is ever deleted.

The folders hold member names against payment amounts, so never copy them into
the repo. Restore commands are in each folder's `manifest.json` and in
`docs/supabase-backup.md`.

## Claude

Claude can run `status` and `backup` when asked. `push` and `confirm-safe` need
your explicit yes in the chat for that specific push, and
`.claude/settings.json` makes the app ask before Claude can run them at all.
Claude never runs `supabase link`, `db reset`, `migration repair` or
`db push --include-all`, and never handles the database password.
