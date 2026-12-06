# `supabase/`: pushing backend changes to live

Merging to `sandbox/mvp-rebuild` deploys the app. A migration in
`supabase/migrations/` goes to the live database ("FMD Database",
`tcdzceodgsftvfdczjpt`) only when someone runs
`scripts/prod/supabase_push.py push`. That script refuses to run until it has a
verified backup and a typed confirmation.

## Why 001–019 are not in `migrations/`

`ais_fmd/data/migrations/001…019` were applied by hand in the Supabase SQL
editor, so the live database has no CLI migration history. If those files were
in `supabase/migrations/`, the first `supabase db push` would try to run every
one of them again. Two problems:

- **017 (seven committees) has deliberately not been run.** It rewrites stored
  transactions, and that needs the treasurer's say-so.
- The others are already live, and re-running them is not something to leave
  to chance.

So the CLI's history starts empty. **Only migrations written from now on go
here**, and those are the only files `db push` can ever run.

`ais_fmd/data/migrations/` stays as the record of what was applied by hand.
When 017 is approved, copy it here under a new timestamped name. It is then
pushed like any other migration and caught by the categorization check below.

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

`link` asks for the database password. Type it there, never in a chat. It
writes `supabase/.temp/` (gitignored). `supabase db dump`, which the backups
use, needs Docker Desktop running.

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
