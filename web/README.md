# web/: the new site (FastAPI + Jinja + HTMX)

The replacement for the Streamlit app. Plan, phases and the page-by-page parity table:
[`docs/web-rewrite.md`](../docs/web-rewrite.md). Kickoff prompt for a Claude session:
[`docs/web-rewrite-prompt.md`](../docs/web-rewrite-prompt.md).

It imports `ais_fmd` (domain, config, data) from the repository root, so the money rules have one copy that
both apps use.

## Run it

From the repository root:

```bash
python3 -m venv .venv && .venv/bin/pip install -r web/requirements.txt
.venv/bin/uvicorn app:app --app-dir web --port 8000 --reload --reload-dir web
```

Then open http://localhost:8000 (Transactions) and http://localhost:8000/plan (Events > Plan).

## Data

- With no `web/.env`, it uses sample data in `web/.sandbox/dev.db`, created on first run.
- To read FMD Staging, copy `.env.example` to `web/.env` and paste the staging secret key (Mason does this).
- `data.py` refuses any other Supabase project, so a live key can never reach this site before cutover.

## What exists so far

| Path | What | State |
|---|---|---|
| `app.py` | Routes and template filters | Transactions and Plan only |
| `data.py` | Reads through `ais_fmd`, with the staging guard | Read-only |
| `planner.py` | The semester planner's rules, on made-up history | In memory, never saved |
| `templates/` | Pages and the partials HTMX swaps in | Matches today's look |
| `static/fmd.css` | Today's design tokens and components | Copied from `ais_fmd/ui/theme.py` |
