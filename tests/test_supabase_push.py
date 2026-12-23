"""
scripts/prod/supabase_push.py: the gates in front of a push to live.

The Supabase CLI is replaced by a fake that keeps a set of applied migrations
and writes dump files, so every gate can be tried without a network, Docker or
credentials. What must hold:

  * nothing runs against a checkout linked to another project, or not linked;
  * no push without a verified backup taken first;
  * no push without the exact typed confirmation; a destructive migration
    needs the longer one; a categorization rewrite needs --treasurer-approved;
  * after a push, LATEST is unchanged until confirm-safe, which takes a fresh
    backup and points LATEST at it; a second push waits for that;
  * backups are never overwritten or deleted.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from .test_scramble_staging import SCHEMA as APP_SCHEMA
from .test_scramble_staging import dump as app_dump

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prod" / "supabase_push.py"
spec = importlib.util.spec_from_file_location("supabase_push", SCRIPT)
sp = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sp  # dataclasses look the module up while it loads
spec.loader.exec_module(sp)

REF = sp.EXPECTED_REF
GOOD_DATA = 'COPY "public"."transactions" ("transactionid", "amount") FROM stdin;\n1\t-5\n\\.\n'


class FakeCli:
    def __init__(self, migrations: Path, *, data: str = GOOD_DATA, schema: str = "-- dump\n",
                 fail: set[str] = frozenset()):
        self.migrations, self.data, self.schema, self.fail = migrations, data, schema, set(fail)
        self.applied: set[str] = set()
        self.calls: list[list[str]] = []

    def __call__(self, args):
        self.calls.append(args)
        verb = " ".join(args[:2])
        if verb in self.fail:
            return subprocess.CompletedProcess(args, 1, "", f"{verb} broke")
        if args[:2] == ["db", "dump"]:
            target = Path(args[args.index("-f") + 1])
            target.write_text(self.data if "--data-only" in args else "-- dump\n" if "--role-only" in args
                              else self.schema, encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, "Dumped\n", "")
        if args[:2] == ["db", "push"]:
            todo = [p.name for p in sorted(self.migrations.glob("*.sql")) if p.name not in self.applied]
            if "--dry-run" in args:
                text = ("Would push these migrations:\n" + "".join(f" • {n}\n" for n in todo)) if todo \
                    else "Remote database is up to date.\n"
                return subprocess.CompletedProcess(args, 0, text, "")
            self.applied.update(todo)
            return subprocess.CompletedProcess(args, 0, "Finished supabase db push.\n", "")
        raise AssertionError(f"unexpected CLI call {args}")

    def pushed(self) -> bool:
        return any(a[:2] == ["db", "push"] and "--dry-run" not in a for a in self.calls)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "supabase" / "migrations").mkdir(parents=True)
    (root / "supabase" / ".temp").mkdir()
    (root / "supabase" / ".temp" / "project-ref").write_text(REF + "\n")
    return root


def options(repo: Path, tmp_path: Path, **extra) -> "sp.Options":
    moments = iter(datetime(2026, 12, 6, 10, minute, tzinfo=timezone.utc) for minute in range(60))
    opts = sp.Options(repo_root=repo, migrations_dir=repo / "supabase" / "migrations",
                      backups=tmp_path / "supabase-backups", **extra)
    opts.now = next(moments)
    return opts


def add(repo: Path, name: str, sql: str) -> Path:
    path = repo / "supabase" / "migrations" / name
    path.write_text(sql, encoding="utf-8")
    return path


def quiet(*_):
    pass


# --- The link ---------------------------------------------------------------------


def test_an_unlinked_checkout_is_refused(repo, tmp_path):
    (repo / "supabase" / ".temp" / "project-ref").unlink()
    cli = FakeCli(repo / "supabase" / "migrations")
    with pytest.raises(sp.PushRefused, match="not linked"):
        sp.cmd_status(cli, options(repo, tmp_path), say=quiet)
    assert cli.calls == []


def test_a_checkout_linked_to_another_project_is_refused(repo, tmp_path):
    (repo / "supabase" / ".temp" / "project-ref").write_text("someotherproject")
    add(repo, "20261206000000_add_thing.sql", "create table x (id int);")
    cli = FakeCli(repo / "supabase" / "migrations")
    with pytest.raises(sp.PushRefused, match="not the live project"):
        sp.cmd_push(cli, options(repo, tmp_path, confirm_ref=f"push {REF}"), say=quiet)
    assert cli.calls == []


# --- A clean push, then confirm-safe ------------------------------------------------


def test_backup_then_confirm_then_push_then_confirm_safe(repo, tmp_path):
    add(repo, "20261206000000_add_thing.sql", "create table public.thing (id int);")
    cli = FakeCli(repo / "supabase" / "migrations")
    opts = options(repo, tmp_path)
    backups = opts.backups
    backups.mkdir()
    (backups / "LATEST").write_text("2026-12-05-before-migrations\n")

    asked = []
    assert sp.cmd_push(cli, opts, ask=lambda q: asked.append(q) or f"push {REF}", say=quiet) == 0
    assert cli.applied == {"20261206000000_add_thing.sql"}
    dump_index = next(i for i, c in enumerate(cli.calls) if c[:2] == ["db", "dump"])
    push_index = next(i for i, c in enumerate(cli.calls) if c[:2] == ["db", "push"] and "--dry-run" not in c)
    assert dump_index < push_index  # the backup is taken before the push
    before = next(backups.glob("*-before-add_thing"))
    assert {p.name for p in before.iterdir()} == {"schema.sql", "data.sql", "roles.sql", "manifest.json"}
    manifest = json.loads((before / "manifest.json").read_text())
    assert manifest["project_ref"] == REF and len(manifest["files"]["data.sql"]["sha256"]) == 64
    assert sp.latest(backups) == "2026-12-05-before-migrations"  # not until someone confirms
    assert (backups / "PENDING.json").exists()

    # A second push waits for confirm-safe.
    add(repo, "20261207000000_next.sql", "create table public.next (id int);")
    with pytest.raises(sp.PushRefused, match="not been confirmed safe"):
        sp.cmd_push(cli, opts, ask=lambda q: f"push {REF}", say=quiet)

    opts.now = datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc)
    assert sp.cmd_confirm_safe(cli, opts, ask=lambda q: "safe", say=quiet) == 0
    after = next(backups.glob("*-after-add_thing"))
    assert sp.latest(backups) == after.name
    assert (after / "push.json").exists() and not (backups / "PENDING.json").exists()
    assert before.exists()  # never deleted


def test_nothing_pending_pushes_nothing_and_takes_no_backup(repo, tmp_path):
    cli = FakeCli(repo / "supabase" / "migrations")
    assert sp.cmd_push(cli, options(repo, tmp_path), ask=lambda q: f"push {REF}", say=quiet) == 0
    assert not cli.pushed() and not any(c[:2] == ["db", "dump"] for c in cli.calls)


# --- Gates that refuse --------------------------------------------------------------


def test_a_wrong_confirmation_pushes_nothing_but_keeps_the_backup(repo, tmp_path):
    add(repo, "20261206000000_add_thing.sql", "create table public.thing (id int);")
    cli = FakeCli(repo / "supabase" / "migrations")
    opts = options(repo, tmp_path)
    with pytest.raises(sp.PushRefused, match="Not confirmed"):
        sp.cmd_push(cli, opts, ask=lambda q: "yes", say=quiet)
    assert not cli.pushed() and list(opts.backups.glob("*-before-*"))


def test_a_failed_backup_means_no_push(repo, tmp_path):
    add(repo, "20261206000000_add_thing.sql", "create table public.thing (id int);")
    cli = FakeCli(repo / "supabase" / "migrations", fail={"db dump"})
    with pytest.raises(sp.PushRefused, match="Dumping schema.sql failed"):
        sp.cmd_push(cli, options(repo, tmp_path, confirm_ref=f"push {REF}"), say=quiet)
    assert not cli.pushed()


def test_a_backup_without_transaction_rows_means_no_push(repo, tmp_path):
    add(repo, "20261206000000_add_thing.sql", "create table public.thing (id int);")
    cli = FakeCli(repo / "supabase" / "migrations", data="-- empty\n")
    with pytest.raises(sp.PushRefused, match="no transaction rows"):
        sp.cmd_push(cli, options(repo, tmp_path, confirm_ref=f"push {REF}"), say=quiet)
    assert not cli.pushed()


def test_a_categorization_rewrite_needs_the_treasurer(repo, tmp_path):
    add(repo, "20261206000000_fold_lines.sql",
        "-- update transactions set purpose = 'x' (a comment does not count)\n"
        "UPDATE public.transactions t SET budget_category = 6 WHERE budget_category = 8;")
    cli = FakeCli(repo / "supabase" / "migrations")
    with pytest.raises(sp.PushRefused, match="treasurer"):
        sp.cmd_push(cli, options(repo, tmp_path, confirm_ref=f"push {REF}"), say=quiet)
    assert not cli.pushed() and not any(c[:2] == ["db", "dump"] for c in cli.calls)

    approved = options(repo, tmp_path, confirm_ref=f"push {REF}", treasurer_approved=True)
    approved.now = datetime(2026, 12, 6, 10, 5, tzinfo=timezone.utc)
    assert sp.cmd_push(cli, approved, say=quiet) == 0 and cli.pushed()


def test_a_destructive_migration_needs_the_longer_confirmation(repo, tmp_path):
    add(repo, "20261206000000_drop_old.sql", "DROP TABLE public.stagingtransactions;")
    cli = FakeCli(repo / "supabase" / "migrations")
    with pytest.raises(sp.PushRefused, match=f"push {REF} destructive"):
        sp.cmd_push(cli, options(repo, tmp_path, confirm_ref=f"push {REF}"), say=quiet)
    assert not cli.pushed()
    again = options(repo, tmp_path, confirm_ref=f"push {REF} destructive")
    again.now = datetime(2026, 12, 6, 10, 5, tzinfo=timezone.utc)  # the refused run's backup is kept
    assert sp.cmd_push(cli, again, say=quiet) == 0


def test_a_badly_named_migration_is_refused(repo, tmp_path):
    add(repo, "020_add_thing.sql", "create table x (id int);")
    cli = FakeCli(repo / "supabase" / "migrations")
    with pytest.raises(sp.PushRefused, match="14-digit timestamp"):
        sp.cmd_push(cli, options(repo, tmp_path, confirm_ref=f"push {REF}"), say=quiet)


def test_confirm_safe_needs_a_pending_push_and_the_word(repo, tmp_path):
    cli = FakeCli(repo / "supabase" / "migrations")
    opts = options(repo, tmp_path)
    with pytest.raises(sp.PushRefused, match="No push is waiting"):
        sp.cmd_confirm_safe(cli, opts, ask=lambda q: "safe", say=quiet)
    opts.backups.mkdir()
    (opts.backups / "PENDING.json").write_text(json.dumps({"migrations": ["x.sql"], "before_backup": "b"}))
    with pytest.raises(sp.PushRefused, match="LATEST is unchanged"):
        sp.cmd_confirm_safe(cli, opts, ask=lambda q: "looks ok", say=quiet)
    assert sp.latest(opts.backups) is None


def test_a_backup_folder_is_never_overwritten(repo, tmp_path):
    cli = FakeCli(repo / "supabase" / "migrations")
    root = tmp_path / "b"
    when = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)
    sp.take_backup(cli, root, "manual", repo_root=repo, now=when)
    with pytest.raises(sp.PushRefused, match="refusing to overwrite"):
        sp.take_backup(cli, root, "manual", repo_root=repo, now=when)


def test_a_manual_backup_becomes_latest_unless_a_push_is_pending(repo, tmp_path):
    cli = FakeCli(repo / "supabase" / "migrations")
    opts = options(repo, tmp_path)
    sp.cmd_backup(cli, opts, say=quiet)
    first = sp.latest(opts.backups)
    assert first and first.endswith("-manual")
    (opts.backups / "PENDING.json").write_text("{}")
    opts.now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    sp.cmd_backup(cli, opts, say=quiet)
    assert sp.latest(opts.backups) == first


# --- The SQL check --------------------------------------------------------------------


@pytest.mark.parametrize("sql, severity", [
    ("UPDATE transactions SET purpose = 'Merch' WHERE transactionid = 3", "blocked"),
    ("update public.\"transactions\" as t set budget_category = 2 from x where t.id = x.id", "blocked"),
    ("ALTER TABLE public.events DROP COLUMN owner", "destructive"),
    ("TRUNCATE public.event_links", "destructive"),
    ("DELETE FROM public.members WHERE term_id = 'FA25'", "destructive"),
    ("ALTER TABLE public.terms ALTER COLUMN dues_rates TYPE jsonb USING dues_rates::jsonb", "destructive"),
    ("ALTER TABLE public.events DISABLE ROW LEVEL SECURITY", "destructive"),
    ("GRANT SELECT ON public.transactions TO anon", "destructive"),
])
def test_dangerous_sql_is_found(sql, severity):
    assert severity in {f.severity for f in sp.lint_sql("m.sql", sql)}


@pytest.mark.parametrize("sql", [
    "CREATE TABLE IF NOT EXISTS public.thing (id int PRIMARY KEY)",
    "ALTER TABLE public.events ADD COLUMN IF NOT EXISTS notes text",
    "UPDATE public.events SET status = 'done' WHERE event_id = 1",
    "-- DROP TABLE public.transactions\nCREATE INDEX IF NOT EXISTS i ON public.events (term_id)",
    "GRANT ALL ON public.thing TO service_role",
])
def test_additive_sql_passes(sql):
    assert sp.lint_sql("m.sql", sql) == []


# --- The repo's own setup ------------------------------------------------------------


REPO = Path(__file__).resolve().parents[1]


# What live's own migration history held on 2026-12-23 (`supabase migration fetch --remote`). The CLI refuses
# a dry run unless every version in that history has a local file, so these twelve sit beside the new ones.
# They are in the history, so `db push` never runs them again.
RECORDED_ON_LIVE = {
    "20261019203323_001_extend_live_schema.sql", "20261019203857_003_enforce_period_locks.sql",
    "20261019203933_005_spot_check_weights.sql", "20261019203935_006_rename_operations.sql",
    "20261019203936_007_statement_balances.sql", "20261019203937_009_budget_term_committee_unique.sql",
    "20261019203938_010_transaction_flags.sql", "20261019203939_012_sponsorship.sql",
    "20261019212454_008_lock_down.sql", "20261026211825_013_profiles.sql",
    "20261030151407_014_committee_plans.sql", "20261103210606_013_model_runs.sql",
}


def test_only_new_migrations_and_the_ones_live_already_recorded_are_here():
    """
    A hand-applied migration that live's history does NOT hold must never be here: `db push` would run
    it again. 017 above all, which rewrites stored transactions and has deliberately not been run.
    """
    names = {p.name for p in (REPO / "supabase" / "migrations").glob("*.sql")}
    assert all(sp.MIGRATION_NAME.match(n) for n in names), names
    assert RECORDED_ON_LIVE <= names, "the CLI refuses a dry run when a recorded version has no local file"
    hand_applied = {p.stem for p in (REPO / "ais_fmd" / "data" / "migrations").glob("*.sql")}
    for name in names - RECORDED_ON_LIVE:
        stem = sp.MIGRATION_NAME.match(name).group(2)
        assert stem not in hand_applied, f"{name} was applied by hand and is not in live's history"
        assert "017" not in name and "seven_committees" not in name, name
    hand_text = {p.read_text() for p in (REPO / "ais_fmd" / "data" / "migrations").glob("*.sql")}
    assert not any((REPO / "supabase" / "migrations" / n).read_text() in hand_text for n in names - RECORDED_ON_LIVE)
    newest_recorded = max(n[:14] for n in RECORDED_ON_LIVE)
    assert all(n[:14] > newest_recorded for n in names - RECORDED_ON_LIVE), "a new migration must sort after the recorded ones"


@pytest.mark.parametrize("args, stdout, stderr", [
    (["db", "push", "--remote", "--dry-run"], subprocess.PIPE, subprocess.STDOUT),   # read whole: the list is on stderr
    (["db", "push", "--remote"], None, None),                                        # on the terminal: the CLI asks there
    (["db", "dump", "--remote", "-f", "x.sql"], subprocess.PIPE, None),
    (["migration", "list", "--remote"], subprocess.PIPE, None),
])
def test_which_of_the_clis_streams_are_read(monkeypatch, args, stdout, stderr):
    """
    The dry run's list is on stderr: unread, status said none would run. The real push must keep the
    terminal: piped, the CLI refuses to ask its own question and pushes nothing.
    """
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(kwargs, command=command)
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(sp.subprocess, "run", fake_run)
    monkeypatch.setattr(sp.shutil, "which", lambda name: "/usr/local/bin/supabase")
    sp.default_runner(args, {"SUPABASE_DB_PASSWORD": "x"})
    assert seen["stdout"] is stdout
    assert seen["stderr"] is stderr
    assert seen["command"] == ["/usr/local/bin/supabase", *args]
    assert "--yes" not in seen["command"]


def test_a_push_whose_output_was_not_captured_still_reads_as_done_or_failed():
    """With the real push on the terminal there is no text to read back, only whether it worked."""
    assert sp._ok(subprocess.CompletedProcess(["supabase"], 0, stdout=None), "The push") == ""
    with pytest.raises(sp.PushRefused, match="The push failed"):
        sp._ok(subprocess.CompletedProcess(["supabase"], 1, stdout=None), "The push")


def test_claude_is_asked_before_a_push_and_denied_the_raw_cli():
    settings = json.loads((REPO / ".claude" / "settings.json").read_text())
    ask, deny = settings["permissions"]["ask"], settings["permissions"]["deny"]
    assert "Bash(.venv/bin/python scripts/prod/supabase_push.py push:*)" in ask
    assert "Bash(.venv/bin/python scripts/prod/supabase_push.py confirm-safe:*)" in ask
    for command in ("db push", "db reset", "link", "migration repair"):
        assert f"Bash(supabase {command}:*)" in deny


def test_the_cli_link_is_gitignored():
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "supabase/.temp/project-ref"], cwd=REPO
    ).returncode == 0
    assert ignored


# --- seed-staging -------------------------------------------------------------------

STAGING = sp.STAGING_REF
STAGING_URL = f"postgresql://postgres.{STAGING}:s3cret%21pw@aws-0-us-east-2.pooler.supabase.com:5432/postgres"


def app_cli(repo):
    """A CLI whose dump looks like the app's own, with made-up people in it."""
    return FakeCli(repo / "supabase" / "migrations", data=app_dump(), schema=APP_SCHEMA)


class FakePsql:
    def __init__(self, fail: bool = False):
        self.fail, self.loaded = fail, ""
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, args, env):
        self.calls.append((args, env))
        if "--single-transaction" in args:   # read now: the files are gone when the command returns
            self.loaded = "".join(Path(args[i + 1]).read_text() for i, a in enumerate(args) if a == "--file")
        if self.fail and "--single-transaction" in args:
            return subprocess.CompletedProcess(args, 3, "", "ERROR:  relation already exists")
        if "select name from pg_available_extensions" in args:
            return subprocess.CompletedProcess(args, 0, "pgcrypto\nuuid-ossp\npg_graphql\n", "")
        return subprocess.CompletedProcess(args, 0, "42\n" if "--tuples-only" in args else "", "")


def seed(repo, tmp_path, pasted, psql=None, cli=None):
    cli = cli or app_cli(repo)
    psql = psql or FakePsql()
    sp.cmd_seed_staging(cli, options(repo, tmp_path), say=quiet, secret=lambda _prompt: pasted, psql=psql)
    return cli, psql


def test_seed_staging_dumps_live_and_loads_it_in_one_transaction(repo, tmp_path):
    cli, psql = seed(repo, tmp_path, STAGING_URL)
    _offered, load, _count = psql.calls
    args, env = load
    assert args[:2] == ["--single-transaction", "--variable"] and "ON_ERROR_STOP=1" in args
    files = [Path(args[i + 1]).name for i, a in enumerate(args) if a == "--file"]
    assert files == ["schema.sql", "data.sql"]  # roles.sql held only built-in roles
    schema_path = Path(args[args.index("--file") + 1])
    assert "staging-seed" not in str(schema_path)  # an adjusted temp copy; the backup is never edited
    assert args[args.index("--dbname") + 1] == (
        f"postgresql://postgres.{STAGING}@aws-0-us-east-2.pooler.supabase.com:5432/postgres")
    assert env == {"PGPASSWORD": "s3cret!pw"}  # unquoted, and only ever in the environment
    assert not any("s3cret" in a for call, _ in psql.calls for a in call)
    assert not cli.pushed()


def test_staging_is_only_ever_sent_the_scrambled_rows(repo, tmp_path):
    _, psql = seed(repo, tmp_path, STAGING_URL)
    assert 'INSERT INTO "public"."transactions"' in psql.loaded
    assert "quimby" not in psql.loaded.lower() and '"auth"."users"' not in psql.loaded
    kept = next((tmp_path / "supabase-backups").glob("*-staging-seed/data.sql"))
    assert "QUIMBY" in kept.read_text()                       # the backup itself stays the real copy
    load_args, _ = psql.calls[1]
    assert str(kept) not in load_args


def test_a_dump_that_cannot_be_scrambled_loads_nothing(repo, tmp_path):
    cli = app_cli(repo)
    cli.schema = APP_SCHEMA.replace('"sponsor_name" "text"', '"sponsor_name" "text",\n    "phone" "text"')
    psql = FakePsql()
    with pytest.raises(sp.PushRefused, match="could not be scrambled, so nothing was loaded.*phone"):
        seed(repo, tmp_path, STAGING_URL, psql=psql, cli=cli)
    assert not any("--single-transaction" in args for args, _ in psql.calls)


def test_seed_staging_leaves_latest_alone(repo, tmp_path):
    backups = tmp_path / "supabase-backups"
    backups.mkdir()
    (backups / "LATEST").write_text("2026-12-05-confirmed\n")
    seed(repo, tmp_path, STAGING_URL)
    assert (backups / "LATEST").read_text() == "2026-12-05-confirmed\n"
    assert [p.name.endswith("-staging-seed") for p in backups.iterdir() if p.is_dir()] == [True]


@pytest.mark.parametrize("pasted, why", [
    (f"postgresql://postgres.{REF}:pw@aws-0-us-east-2.pooler.supabase.com:5432/postgres", "LIVE"),
    ("postgresql://postgres.someoneelse:pw@aws-0-us-east-2.pooler.supabase.com:5432/postgres", "not for FMD Staging"),
    (f"postgresql://postgres.{STAGING}:[YOUR-DATABASE-PASSWORD]@aws-1-us-east-2.pooler.supabase.com:5432/postgres",
     "YOUR-DATABASE-PASSWORD"),
    (f"postgresql://postgres.{STAGING}:[YOUR-PASSWORD]@aws-0-us-east-2.pooler.supabase.com:5432/postgres",
     "YOUR-DATABASE-PASSWORD"),
    (f"https://{STAGING}.supabase.co", "postgresql://"),
])
def test_seed_staging_refuses_anything_but_staging_before_touching_anything(repo, tmp_path, pasted, why):
    cli, psql = FakeCli(repo / "supabase" / "migrations"), FakePsql()
    with pytest.raises(sp.PushRefused, match=why):
        seed(repo, tmp_path, pasted, psql=psql, cli=cli)
    assert cli.calls == [] and psql.calls == []
    assert not (tmp_path / "supabase-backups").exists()


def test_seed_staging_needs_the_live_link(repo, tmp_path):
    (repo / "supabase" / ".temp" / "project-ref").write_text(STAGING)
    with pytest.raises(sp.PushRefused, match="not the live project"):
        seed(repo, tmp_path, STAGING_URL)


def test_a_failed_load_is_reported_and_the_backup_kept(repo, tmp_path):
    with pytest.raises(sp.PushRefused, match="staging was left as it was"):
        seed(repo, tmp_path, STAGING_URL, psql=FakePsql(fail=True))
    assert any((tmp_path / "supabase-backups").glob("*-staging-seed/data.sql"))


# --- Live's database password (CLI 3.x no longer keeps it at link time) -------------


def test_the_live_password_is_asked_once_and_only_ever_passed_in_the_environment(monkeypatch):
    monkeypatch.delenv("SUPABASE_DB_PASSWORD", raising=False)
    asked, seen = [], []
    run = sp.with_live_password(lambda args, env: seen.append((args, env)) or subprocess.CompletedProcess(args, 0, "", ""),
                                secret=lambda prompt: asked.append(prompt) or "hunter2")
    run(["db", "dump", "--remote"])
    run(["db", "push", "--remote", "--dry-run"])
    assert len(asked) == 1
    assert all(env == {"SUPABASE_DB_PASSWORD": "hunter2"} for _, env in seen)
    assert not any("hunter2" in a for args, _ in seen for a in args)


def test_a_password_already_in_the_environment_is_not_asked_for(monkeypatch):
    monkeypatch.setenv("SUPABASE_DB_PASSWORD", "from-env")
    seen = []
    run = sp.with_live_password(lambda args, env: seen.append(env) or subprocess.CompletedProcess(args, 0, "", ""),
                                secret=lambda prompt: pytest.fail("should not ask"))
    run(["db", "dump", "--remote"])
    assert seen == [{"SUPABASE_DB_PASSWORD": "from-env"}]


def test_no_password_runs_nothing(monkeypatch):
    monkeypatch.delenv("SUPABASE_DB_PASSWORD", raising=False)
    run = sp.with_live_password(lambda args, env: pytest.fail("should not run"), secret=lambda prompt: "")
    with pytest.raises(sp.PushRefused, match="No live database password"):
        run(["db", "dump", "--remote"])


BUILT_IN_ONLY = """
ALTER ROLE "anon" WITH NOSUPERUSER INHERIT NOCREATEROLE;
ALTER ROLE "supabase_admin" WITH SUPERUSER;
CREATE ROLE "supabase_storage_admin";
ALTER ROLE "postgres" SET search_path TO public;
"""


def test_built_in_roles_are_not_custom():
    assert sp.custom_roles(BUILT_IN_ONLY) == []


def _seed_with_roles(repo, tmp_path, roles_sql):
    cli = app_cli(repo)
    real = cli.__call__

    def runner(args):
        result = real(args)
        if "--role-only" in args:
            Path(args[args.index("-f") + 1]).write_text(roles_sql)
        return result

    psql = FakePsql()
    sp.cmd_seed_staging(runner, options(repo, tmp_path), say=quiet, secret=lambda _p: STAGING_URL, psql=psql)
    return psql


NO_LOGIN_ROLE = ('CREATE ROLE "treasury_user";\n'
                 'ALTER ROLE "treasury_user" WITH INHERIT NOCREATEROLE NOCREATEDB NOLOGIN NOBYPASSRLS;\n')


def test_a_no_login_role_of_live_is_recreated_before_the_schema(repo, tmp_path):
    psql = _seed_with_roles(repo, tmp_path, BUILT_IN_ONLY + NO_LOGIN_ROLE)
    args, _ = psql.calls[1]
    commands = [args[i + 1] for i, a in enumerate(args) if a == "--command"]
    assert commands[:2] == NO_LOGIN_ROLE.strip().splitlines()
    assert not any("supabase_admin" in c or '"anon"' in c for c in commands)
    assert args.index("--command") < args.index("--file")  # roles exist before the GRANTs run


@pytest.mark.parametrize("attrs", ["LOGIN", "NOINHERIT LOGIN", "NOLOGIN PASSWORD 'SCRAM-SHA-256$x'"])
def test_a_role_that_can_log_in_stops_the_load(repo, tmp_path, attrs):
    roles = BUILT_IN_ONLY + f'CREATE ROLE "reporter";\nALTER ROLE "reporter" WITH {attrs};\n'
    with pytest.raises(sp.PushRefused, match="reporter"):
        _seed_with_roles(repo, tmp_path, roles)


def test_seed_staging_can_reuse_a_finished_backup_without_contacting_live(repo, tmp_path):
    cli = app_cli(repo)
    first = sp.take_backup(cli, tmp_path / "supabase-backups", "staging-seed", repo_root=repo,
                           now=datetime(2026, 12, 6, 6, 5, tzinfo=timezone.utc))
    cli.calls.clear()
    (repo / "supabase" / ".temp" / "project-ref").unlink()  # not even linked: live is never asked
    psql = FakePsql()
    sp.cmd_seed_staging(cli, options(repo, tmp_path, from_backup=first.name), say=quiet,
                        secret=lambda _p: STAGING_URL, psql=psql)
    assert cli.calls == []
    assert first.is_dir() and "CORNER COFFEE" in psql.loaded


def test_an_unfinished_backup_is_not_loaded(repo, tmp_path):
    half = tmp_path / "supabase-backups" / "2026-12-06-050623-staging-seed"
    half.mkdir(parents=True)
    (half / "schema.sql").write_text("")
    psql = FakePsql()
    with pytest.raises(sp.PushRefused, match="not a finished backup"):
        sp.cmd_seed_staging(FakeCli(repo / "supabase" / "migrations"),
                            options(repo, tmp_path, from_backup=half.name), say=quiet,
                            secret=lambda _p: STAGING_URL, psql=psql)
    assert psql.calls == []


SCHEMA = ('CREATE EXTENSION IF NOT EXISTS "pgcrypto" WITH SCHEMA "extensions";\n'
          'CREATE EXTENSION IF NOT EXISTS "pgjwt" WITH SCHEMA "extensions";\n'
          'CREATE TABLE IF NOT EXISTS "public"."terms" ("termid" bigint);\n')


def test_an_unused_extension_staging_lacks_is_left_out():
    out, dropped = sp.drop_unavailable_extensions(SCHEMA, {"pgcrypto"})
    assert dropped == ["pgjwt"]
    assert "pgjwt" not in out and "pgcrypto" in out and "terms" in out


def test_an_extension_staging_lacks_but_live_uses_is_refused():
    with pytest.raises(sp.PushRefused, match="pgjwt"):
        sp.drop_unavailable_extensions(SCHEMA + "-- uses pgjwt: select extensions.sign('{}', 'k');\n", {"pgcrypto"})
