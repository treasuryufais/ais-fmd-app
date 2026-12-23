"""
Push reviewed backend changes to the LIVE Supabase project, gated and backed up.

    python scripts/prod/supabase_push.py status          # read-only: link check + dry run
    python scripts/prod/supabase_push.py backup          # a verified backup, nothing else
    python scripts/prod/supabase_push.py push            # backup -> confirm -> push -> verify
    python scripts/prod/supabase_push.py confirm-safe    # after checking the live app: new backup becomes LATEST
    python scripts/prod/supabase_push.py seed-staging    # load a scrambled copy of live into FMD Staging

Merging to `main` deploys the app to production, and this pushes
schema to the production database. Both are live the moment they happen, so
every push goes through the same steps, in this order:

  1. The CLI must be linked to the expected project (`EXPECTED_REF`). A push
     to the wrong project is refused before anything else runs.
  2. `supabase db push --dry-run` says exactly which files would run. Only
     files in `supabase/migrations/` can run; nothing else in the repo is
     ever pushed (see supabase/README.md for why 001-019 are not there).
  3. Each pending file is read for statements that destroy or rewrite data
     (DROP, TRUNCATE, DELETE, retyping a column, opening access). Anything
     that writes a charge's committee or purpose is BLOCKED unless
     `--treasurer-approved` is passed: stored categorizations are the record.
  4. A full backup is taken into `supabase-backups/<date>-before-<names>/`
     (schema, data and roles via `supabase db dump`) and checked to contain
     real transaction rows. If it fails, nothing is pushed.
  5. A person types the confirmation (or passes `--confirm-ref`, which Claude
     does only after the user approves that push in chat). A destructive
     migration needs a longer confirmation.
  6. `supabase db push` runs, and a second dry run must show nothing pending.
  7. The push is recorded as PENDING. Once someone has checked the live app,
     `confirm-safe` takes a fresh backup and makes it the LATEST known-good
     copy. Until then LATEST still names the last confirmed backup, and a
     second push is refused.

Backups are never deleted by this script. They hold member names against
payment amounts: they live outside the repo (see `backup_root`) and must never
be committed.

CREDENTIALS. Run `supabase login` and `supabase link --project-ref <ref>`
yourself, once, in your own terminal. Since CLI 3.x, `link` no longer stores
the database password, and without one the CLI logs in through a temporary
role that live's connection pooler refuses ("EAUTHQUERY ... invalid secret
format"). So the first command that reaches live asks for live's database
password, hidden, unless SUPABASE_DB_PASSWORD is already set, and hands it to
the CLI through that environment variable: never printed, never on a command
line, never stored. `supabase db dump` needs Docker running.

STAGING. `seed-staging` fills the FMD Staging project (`STAGING_REF`) with a
SCRAMBLED copy of live: made-up people, amounts moved by up to about 14%, notes
replaced, no sign-in accounts (scramble_staging.py says what happens to every
column). It dumps live with the same checked backup as a push (LATEST is not
touched), scrambles it on this computer, then loads the result into staging
with `psql` in ONE transaction: if any statement fails, staging is left as it
was. There is no way to load the real rows. It asks for staging's connection
string with the input hidden, refuses any string that names the live project,
and hands the password to psql through PGPASSWORD, never on a command line. It
needs `psql` (`brew install libpq`).
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit, urlunsplit

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO_ROOT / "supabase" / "migrations"

# The live project ("FMD Database"). Not a secret -- it is in every API URL --
# but it is the one thing that must match before anything is pushed.
EXPECTED_REF = "tcdzceodgsftvfdczjpt"

# The staging project ("FMD Staging"): a copy of live that the aisfmd-staging
# app reads, for checking a change before it reaches production.
STAGING_REF = "fwvrnluxkechvhitsgyu"

MIGRATION_NAME = re.compile(r"^(\d{14})_([a-z0-9_]+)\.sql$")

Runner = Callable[[list[str]], subprocess.CompletedProcess]
Psql = Callable[[list[str], dict], subprocess.CompletedProcess]
Ask = Callable[[str], str]


class PushRefused(Exception):
    """A gate said no. Nothing after it has run."""


# --- Where things live --------------------------------------------------------


def backup_root(repo_root: Path = REPO_ROOT) -> Path:
    """
    `supabase-backups/` beside the main checkout -- the folder the 2026-12-05
    pre-migration backup is already in. Worktrees resolve to the same place
    through git's common directory. Override with AIS_FMD_BACKUP_DIR.
    """
    override = os.environ.get("AIS_FMD_BACKUP_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=repo_root, capture_output=True, text=True, check=True,
        ).stdout.strip()
        main_checkout = Path(common).parent
    except (OSError, subprocess.CalledProcessError):
        main_checkout = repo_root
    return main_checkout.parent / "supabase-backups"


def linked_ref(repo_root: Path = REPO_ROOT) -> str | None:
    """The project `supabase link` connected this checkout to, if any."""
    try:
        return (repo_root / "supabase" / ".temp" / "project-ref").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def local_migrations(directory: Path = MIGRATIONS) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.suffix == ".sql")


# --- Reading SQL for danger -----------------------------------------------------


@dataclass
class Finding:
    file: str
    severity: str  # "blocked" or "destructive"
    what: str
    statement: str


_CATEGORIZATION = re.compile(
    r"\bupdate\s+(?:public\.)?\"?transactions\"?\b[^;]*?\bset\b[^;]*?\b(budget_category|purpose)\b",
    re.IGNORECASE | re.DOTALL,
)
_DESTRUCTIVE = [
    (re.compile(r"\bdrop\s+(table|schema|column|view|function|type|policy|index)\b", re.I), "drops a {0}"),
    (re.compile(r"\btruncate\b", re.I), "truncates a table"),
    (re.compile(r"\bdelete\s+from\b", re.I), "deletes rows"),
    (re.compile(r"\balter\s+column\s+\S+\s+(?:set\s+data\s+)?type\b", re.I), "retypes a column"),
    (re.compile(r"\bdrop\s+constraint\b", re.I), "drops a constraint"),
    (re.compile(r"\bdisable\s+row\s+level\s+security\b", re.I), "turns off row level security"),
    (re.compile(r"\bgrant\b[^;]*\bto\s+(anon|authenticated|public)\b", re.I), "grants access to {0}"),
]


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", sql)


def lint_sql(name: str, sql: str) -> list[Finding]:
    """What in this file could lose, rewrite or expose live data. Comments are ignored."""
    findings: list[Finding] = []
    for statement in (s.strip() for s in _strip_comments(sql).split(";")):
        if not statement:
            continue
        short = " ".join(statement.split())[:160]
        match = _CATEGORIZATION.search(statement)
        if match:
            findings.append(Finding(
                name, "blocked",
                f"rewrites transactions.{match.group(1).lower()} -- stored categorizations are the record",
                short,
            ))
        for pattern, label in _DESTRUCTIVE:
            hit = pattern.search(statement)
            if hit:
                findings.append(Finding(name, "destructive", label.format(*(g.lower() for g in hit.groups())), short))
    return findings


# --- Talking to the CLI ---------------------------------------------------------


def default_runner(args: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
    """
    The Supabase CLI, from the repo root. Which of its streams are read here depends on the command,
    and both exceptions were found on the first real run against live (2026-12-23):

    - A dry run: both streams are captured. Its "Would push these migrations" list is written to
      stderr, and that list is the whole answer `pending` is after. Left on the terminal it was shown
      to the person and never read, so `status` printed the file and then said "0 migration(s) would
      run". A dry run asks nothing, so nothing is hidden by capturing it.
    - The real push: nothing is captured. The CLI asks its own "Apply N migration(s)?" before it
      changes a hosted database, and refuses to ask ("stdout is not a terminal. Nothing was changed")
      when its output is piped. It is left on the terminal so the person answers it there, after the
      typed confirmation here. `--yes` is deliberately not passed: that question stays a person's.

    Everything else: stdout is captured for the checks, and prompts on stderr still reach the terminal.
    """
    binary = shutil.which("supabase")
    command = [binary, *args] if binary else ["npx", "--yes", "supabase@latest", *args]
    dry_run = "--dry-run" in args
    real_push = args[:2] == ["db", "push"] and not dry_run
    return subprocess.run(command, cwd=REPO_ROOT,
                          stdout=None if real_push else subprocess.PIPE,
                          stderr=subprocess.STDOUT if dry_run else None, text=True,
                          env={**os.environ, **(env or {})})


def with_live_password(run: Callable[[list[str], dict], subprocess.CompletedProcess],
                       secret: Ask = getpass.getpass) -> Runner:
    """
    A runner that hands the CLI live's database password via SUPABASE_DB_PASSWORD.
    Asked for once, hidden, at the first CLI call, so a command refused before
    it reaches live never asks.
    """
    password = os.environ.get("SUPABASE_DB_PASSWORD") or None

    def runner(args: list[str]) -> subprocess.CompletedProcess:
        nonlocal password
        if password is None:
            password = secret("FMD Database (live) database password. What you type stays hidden: ") or None
            if password is None:
                raise PushRefused("No live database password given. Nothing was run.")
        return run(args, {"SUPABASE_DB_PASSWORD": password})

    return runner


def _ok(result: subprocess.CompletedProcess, what: str) -> str:
    output = (result.stdout or "") + (getattr(result, "stderr", None) or "")
    if result.returncode != 0:
        raise PushRefused(f"{what} failed (exit {result.returncode}):\n{output.strip()}")
    return output


def check_link(repo_root: Path, expected: str) -> None:
    ref = linked_ref(repo_root)
    if ref is None:
        raise PushRefused(
            "This checkout is not linked. In your own terminal run:\n"
            f"    supabase login\n    supabase link --project-ref {expected}"
        )
    if ref != expected:
        raise PushRefused(f"Linked to {ref}, not the live project {expected}. Refusing to touch it.")


def pending(run: Runner, migrations: list[Path]) -> tuple[list[Path], str]:
    """The local files the dry run says would be pushed, and its full output."""
    output = _ok(run(["db", "push", "--remote", "--dry-run"]), "The dry run")
    return [p for p in migrations if p.name in output], output


# --- Backups ---------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_head(repo_root: Path) -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def take_backup(run: Runner, root: Path, label: str, *, repo_root: Path = REPO_ROOT,
                now: datetime | None = None) -> Path:
    """
    schema.sql, data.sql and roles.sql via `supabase db dump`, checked, with a
    manifest. Raises (leaving the half-made folder for inspection) if a dump
    fails or data.sql holds no transaction rows.
    """
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d-%H%M%S")
    folder = root / f"{stamp}-{label}"
    if folder.exists():
        raise PushRefused(f"{folder} already exists; refusing to overwrite a backup.")
    folder.mkdir(parents=True)
    for name, extra in (("schema.sql", []), ("data.sql", ["--data-only"]), ("roles.sql", ["--role-only"])):
        _ok(run(["db", "dump", "--remote", *extra, "-f", str(folder / name)]), f"Dumping {name}")
        if not (folder / name).is_file():
            raise PushRefused(f"`supabase db dump` reported success but wrote no {name}.")

    data = (folder / "data.sql").read_text(encoding="utf-8", errors="replace")
    if not re.search(r'^(COPY|INSERT INTO) "?public"?\."?transactions"?', data, re.MULTILINE):
        raise PushRefused(
            f"{folder / 'data.sql'} has no transaction rows -- the backup did not capture the data. "
            "Nothing was pushed."
        )
    manifest = {
        "taken_at": datetime.now(timezone.utc).isoformat(),
        "label": label,
        "project_ref": linked_ref(repo_root),
        "git_commit": _git_head(repo_root),
        "files": {p.name: {"bytes": p.stat().st_size, "sha256": _sha256(p)} for p in sorted(folder.glob("*.sql"))},
        "restore": 'psql "$DB_URL" -f roles.sql && psql "$DB_URL" -f schema.sql && psql "$DB_URL" -f data.sql',
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return folder


def set_latest(root: Path, folder: Path) -> None:
    """Name the backup someone has confirmed is good."""
    (root / "LATEST").write_text(folder.name + "\n", encoding="utf-8")


def latest(root: Path) -> str | None:
    try:
        return (root / "LATEST").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


# --- The commands -----------------------------------------------------------------


# --- Staging ------------------------------------------------------------------------


def find_psql() -> str | None:
    """psql on PATH, or Homebrew's keg-only libpq, which is not on PATH by default."""
    found = shutil.which("psql")
    if found:
        return found
    for candidate in ("/opt/homebrew/opt/libpq/bin/psql", "/usr/local/opt/libpq/bin/psql"):
        if Path(candidate).is_file():
            return candidate
    return None


def default_psql(args: list[str], env: dict) -> subprocess.CompletedProcess:
    binary = find_psql()
    if binary is None:
        raise PushRefused("psql is not installed. In your own terminal run:\n    brew install libpq")
    return subprocess.run([binary, *args], env={**os.environ, **env},
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def staging_target(pasted: str, staging_ref: str, live_ref: str) -> tuple[str, str]:
    """
    Split a pasted connection string into (the URL without its password, the
    password). Refuses anything that is not the staging project, and above all
    anything that names live: this command writes to whatever it is given.
    """
    url = (pasted or "").strip()
    if live_ref in url:
        raise PushRefused("That connection string is for the LIVE project. Nothing was copied.")
    if staging_ref not in url:
        raise PushRefused(f"That connection string is not for FMD Staging ({staging_ref}). Nothing was copied.")
    if "[YOUR-" in url.upper():  # before parsing: the brackets read as an IPv6 address
        raise PushRefused("Put the FMD Staging database password in place of [YOUR-DATABASE-PASSWORD] "
                          "(brackets included). Nothing was copied.")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises on a malformed host or port
    except ValueError:
        raise PushRefused("That doesn't look like a postgresql:// connection string. Nothing was copied.") from None
    if parts.scheme not in ("postgres", "postgresql") or not parts.hostname or not parts.username:
        raise PushRefused("That doesn't look like a postgresql:// connection string. Nothing was copied.")
    password = unquote(parts.password or "")
    if not password:
        raise PushRefused("That connection string has no password in it. Nothing was copied.")
    netloc = f"{parts.username}@{parts.hostname}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment)), password


# Every Supabase project is created with these. They are locked ("reserved"):
# replaying live's ALTER ROLE for them into another project fails, and there is
# nothing to copy, because the new project already has them.
_BUILT_IN_ROLES = {
    "anon", "authenticated", "authenticator", "service_role", "dashboard_user", "pgbouncer",
    "postgres", "cli_login_postgres", "pgsodium_keyholder", "pgsodium_keyiduser", "pgsodium_keymaker",
}
_ROLE_STATEMENT = re.compile(r'^\s*(?:CREATE|ALTER)\s+ROLE\s+"?([A-Za-z0-9_]+)"?', re.IGNORECASE | re.MULTILINE)


def custom_roles(roles_sql: str) -> list[str]:
    """Roles in a role dump that a fresh Supabase project would not already have."""
    names = {m.group(1) for m in _ROLE_STATEMENT.finditer(roles_sql)}
    return sorted(n for n in names if n.lower() not in _BUILT_IN_ROLES
                  and not n.lower().startswith(("supabase_", "pg_")))


_CAN_LOG_IN = re.compile(r"(?<![A-Za-z])LOGIN\b|\bPASSWORD\b", re.IGNORECASE)


def role_statements(roles_sql: str, names: set[str]) -> list[str]:
    """The CREATE/ALTER ROLE lines for these roles, one statement per line as pg_dump writes them."""
    out = []
    for line in roles_sql.splitlines():
        match = _ROLE_STATEMENT.match(line)
        if match and match.group(1) in names:
            out.append(line.strip())
    return out


_CREATE_EXTENSION = re.compile(r'^CREATE EXTENSION IF NOT EXISTS "?([A-Za-z0-9_-]+)"?[^\n]*\n', re.MULTILINE)


def drop_unavailable_extensions(schema_sql: str, available: set[str]) -> tuple[str, list[str]]:
    """
    Remove CREATE EXTENSION lines for extensions the target doesn't offer (a
    Postgres 17 project has no pgjwt, say), but only where nothing else in the
    schema mentions the extension. If something uses it, refuse instead.
    """
    dropped = []
    for match in list(_CREATE_EXTENSION.finditer(schema_sql)):
        name = match.group(1)
        if name in available:
            continue
        rest = schema_sql.replace(match.group(0), "")
        if name in rest:
            raise PushRefused(f"Staging doesn't offer the {name} extension, and live's schema uses it. "
                              "Nothing was loaded into staging.")
        schema_sql, dropped = rest, [*dropped, name]
    return schema_sql, dropped


def _psql_ok(result: subprocess.CompletedProcess, what: str) -> str:
    if result.returncode != 0:
        tail = "\n".join(((result.stderr or "") + (result.stdout or "")).strip().splitlines()[-15:])
        raise PushRefused(f"{what} failed (exit {result.returncode}):\n{tail}")
    return result.stdout or ""


@dataclass
class Options:
    expected_ref: str = EXPECTED_REF
    staging_ref: str = STAGING_REF
    from_backup: str | None = None
    confirm_ref: str | None = None
    treasurer_approved: bool = False
    repo_root: Path = REPO_ROOT
    migrations_dir: Path = MIGRATIONS
    backups: Path = field(default_factory=backup_root)
    now: datetime | None = None


def _report(findings: list[Finding], say) -> None:
    for finding in findings:
        say(f"  [{finding.severity}] {finding.file}: {finding.what}\n      {finding.statement}")


def cmd_status(run: Runner, opts: Options, ask: Ask = input, say=print) -> int:
    check_link(opts.repo_root, opts.expected_ref)
    files, output = pending(run, local_migrations(opts.migrations_dir))
    say(output.strip())
    say(f"\nLinked to {opts.expected_ref}. {len(files)} migration(s) would run: "
        f"{', '.join(p.name for p in files) or 'none'}.")
    _report([f for p in files for f in lint_sql(p.name, p.read_text(encoding="utf-8"))], say)
    say(f"LATEST confirmed backup: {latest(opts.backups) or 'none recorded'}")
    if (opts.backups / "PENDING.json").exists():
        say("A push is waiting for confirm-safe.")
    return 0


def cmd_backup(run: Runner, opts: Options, ask: Ask = input, say=print) -> int:
    check_link(opts.repo_root, opts.expected_ref)
    folder = take_backup(run, opts.backups, "manual", repo_root=opts.repo_root, now=opts.now)
    say(f"Backup written and checked: {folder}")
    if (opts.backups / "PENDING.json").exists():
        say("A push is waiting for confirm-safe, so LATEST was left as it was.")
    else:
        set_latest(opts.backups, folder)
        say("It is now LATEST.")
    return 0


def cmd_push(run: Runner, opts: Options, ask: Ask = input, say=print) -> int:
    root = opts.backups
    if (root / "PENDING.json").exists():
        raise PushRefused(
            f"The last push has not been confirmed safe ({root / 'PENDING.json'}). Check the live app, "
            "then run confirm-safe (or restore from its before-backup) first."
        )
    check_link(opts.repo_root, opts.expected_ref)
    files, output = pending(run, local_migrations(opts.migrations_dir))
    say(output.strip())
    if not files:
        say("Nothing to push.")
        return 0
    for path in files:
        if not MIGRATION_NAME.match(path.name):
            raise PushRefused(f"{path.name} is not named <14-digit timestamp>_<snake_case>.sql.")

    findings = [f for p in files for f in lint_sql(p.name, p.read_text(encoding="utf-8"))]
    _report(findings, say)
    if any(f.severity == "blocked" for f in findings) and not opts.treasurer_approved:
        raise PushRefused(
            "A pending migration rewrites stored categorizations. That needs the treasurer's explicit "
            "approval: rerun with --treasurer-approved once they have said yes."
        )

    names = "-".join(MIGRATION_NAME.match(p.name).group(2) for p in files)[:80]
    before = take_backup(run, root, f"before-{names}", repo_root=opts.repo_root, now=opts.now)
    say(f"Backup written and checked: {before}")

    destructive = any(f.severity == "destructive" for f in findings)
    expected_answer = f"push {opts.expected_ref}" + (" destructive" if destructive else "")
    answer = opts.confirm_ref if opts.confirm_ref is not None else ask(
        f"\nAbout to run {len(files)} migration(s) on the LIVE database.\n"
        f"Type `{expected_answer}` to continue: "
    )
    if (answer or "").strip() != expected_answer:
        raise PushRefused(f"Not confirmed (expected `{expected_answer}`). Nothing was pushed; the backup is kept.")

    _ok(run(["db", "push", "--remote"]), "The push")
    still, _ = pending(run, files)
    if still:
        raise PushRefused(
            f"The push ran but {', '.join(p.name for p in still)} still show as pending. "
            f"Check `supabase migration list`. Backup from before: {before}"
        )
    (root / "PENDING.json").write_text(json.dumps({
        "pushed_at": datetime.now(timezone.utc).isoformat(),
        "migrations": [p.name for p in files],
        "before_backup": before.name,
        "previous_latest": latest(root),
    }, indent=2), encoding="utf-8")
    say(
        f"\nPushed {', '.join(p.name for p in files)}.\n"
        "Now check the live app. When it works, run:\n"
        "    python scripts/prod/supabase_push.py confirm-safe\n"
        f"If it doesn't, restore from {before} (its manifest.json has the commands)."
    )
    return 0


def cmd_confirm_safe(run: Runner, opts: Options, ask: Ask = input, say=print) -> int:
    root = opts.backups
    marker = root / "PENDING.json"
    if not marker.exists():
        raise PushRefused("No push is waiting for confirmation.")
    record = json.loads(marker.read_text(encoding="utf-8"))
    answer = opts.confirm_ref if opts.confirm_ref is not None else ask(
        f"Has someone checked the live app after {', '.join(record['migrations'])}? Type `safe`: "
    )
    if (answer or "").strip().lower() != "safe":
        raise PushRefused("Not confirmed. LATEST is unchanged.")
    check_link(opts.repo_root, opts.expected_ref)
    label = "after-" + "-".join(
        (MIGRATION_NAME.match(n).group(2) if MIGRATION_NAME.match(n) else n) for n in record["migrations"]
    )[:80]
    after = take_backup(run, root, label, repo_root=opts.repo_root, now=opts.now)
    set_latest(root, after)
    marker.rename(after / "push.json")
    say(f"Confirmed. {after} is now the LATEST known-good backup. "
        f"The before-backup is kept: {record['before_backup']}")
    return 0


def _scrambler():
    """scramble_staging.py, beside this file. Loaded only here: it needs pandas and the app, a push does not."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import scramble_staging

    return scramble_staging


def cmd_seed_staging(run: Runner, opts: Options, ask: Ask = input, say=print, *,
                     secret: Ask = getpass.getpass, psql: Psql = default_psql) -> int:
    if opts.from_backup is None:
        check_link(opts.repo_root, opts.expected_ref)  # the copy is read from live
    url, password = staging_target(secret(
        "Paste FMD Staging's connection string (Connect > Session pooler), with its password\n"
        "in place of [YOUR-DATABASE-PASSWORD]. What you paste stays hidden: "
    ), opts.staging_ref, opts.expected_ref)
    env = {"PGPASSWORD": password}

    if opts.from_backup is None:
        folder = take_backup(run, opts.backups, "staging-seed", repo_root=opts.repo_root, now=opts.now)
        say(f"Live copied and checked: {folder} (LATEST unchanged).")
    else:
        # A backup this script already took and checked: the manifest is only written after that.
        folder = opts.backups / Path(opts.from_backup).name
        if not (folder / "manifest.json").is_file():
            raise PushRefused(f"{folder} is not a finished backup (no manifest.json). Nothing was loaded.")
        say(f"Loading the existing backup {folder.name}; live is not contacted.")

    # Staging already has Supabase's built-in roles and may not alter them, so
    # only live's own roles are copied -- and only ones nobody can log in as:
    # copying a login role would copy a working credential.
    roles_sql = (folder / "roles.sql").read_text(encoding="utf-8", errors="replace")
    extra = custom_roles(roles_sql)
    statements = role_statements(roles_sql, set(extra))
    can_log_in = sorted({_ROLE_STATEMENT.match(s).group(1) for s in statements if _CAN_LOG_IN.search(s)})
    if can_log_in:
        raise PushRefused(
            f"Live has roles that can log in: {', '.join(can_log_in)}. Copying them would copy a "
            "credential, so nothing was loaded into staging. A person needs to decide about them."
        )
    if extra:
        say(f"Copying live's own no-login role(s): {', '.join(extra)}.")

    offered = _psql_ok(psql(["--tuples-only", "--no-align", "--command",
                             "select name from pg_available_extensions", "--dbname", url], env),
                       "Asking staging which extensions it offers")
    schema_sql, dropped = drop_unavailable_extensions(
        (folder / "schema.sql").read_text(encoding="utf-8"), {n.strip() for n in offered.splitlines() if n.strip()})
    if dropped:
        say(f"Skipping extension(s) staging doesn't offer and live's schema doesn't use: {', '.join(dropped)}.")

    # Names and amounts are replaced here, before anything is sent, so staging never holds a real one.
    # The key is used once and forgotten: nobody can work back from a made-up name, this script included.
    scrambler = _scrambler()
    try:
        data_sql, copied = scrambler.scramble((folder / "data.sql").read_text(encoding="utf-8"), schema_sql,
                                              secrets.token_bytes(32))
    except scrambler.ScrambleRefused as refused:
        raise PushRefused(f"The copy could not be scrambled, so nothing was loaded. {refused}") from refused
    say(f"Names and amounts scrambled in {sum(copied.values())} rows across {len(copied)} tables. "
        "Sign-in accounts and sessions are not copied.")

    # The backup itself is never edited: what is loaded goes to private temp files.
    with tempfile.TemporaryDirectory() as scratch:
        schema_file, data_file = Path(scratch) / "schema.sql", Path(scratch) / "data.sql"
        schema_file.write_text(schema_sql, encoding="utf-8")
        data_file.write_text(data_sql, encoding="utf-8")
        _psql_ok(psql([
            "--single-transaction", "--variable", "ON_ERROR_STOP=1", "--quiet",
            *[arg for statement in statements for arg in ("--command", statement)],
            "--file", str(schema_file),
            "--command", "SET session_replication_role = replica",
            "--file", str(data_file),
            "--dbname", url,
        ], env), "Loading the copy into staging (staging was left as it was)")

    counted = _psql_ok(psql(["--tuples-only", "--no-align", "--command",
                             "select count(*) from public.transactions", "--dbname", url], env),
                       "Counting staging's transactions").strip()
    say(f"FMD Staging ({opts.staging_ref}) now holds a scrambled copy of live: {counted} transactions.")
    return 0


COMMANDS = {"status": cmd_status, "backup": cmd_backup, "push": cmd_push, "confirm-safe": cmd_confirm_safe,
            "seed-staging": cmd_seed_staging}


def main(argv: list[str] | None = None, run: Runner | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=list(COMMANDS))
    parser.add_argument("--confirm-ref",
                        help="the typed confirmation, for a run the user approved in chat (push / confirm-safe)")
    parser.add_argument("--treasurer-approved", action="store_true",
                        help="allow a migration that rewrites transactions.budget_category or purpose")
    parser.add_argument("--from-backup", metavar="FOLDER",
                        help="seed-staging: load this finished backup instead of taking a new one")
    args = parser.parse_args(argv)
    opts = Options(confirm_ref=args.confirm_ref, treasurer_approved=args.treasurer_approved,
                   from_backup=args.from_backup)
    try:
        return COMMANDS[args.command](run or with_live_password(default_runner), opts)
    except PushRefused as refusal:
        print(f"\nREFUSED: {refusal}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
