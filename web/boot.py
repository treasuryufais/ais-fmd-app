"""
Runs before anything imports `ais_fmd`. Every module in web/ imports this first.

It does four things, in this order:

  1. Puts `ais_fmd` on the import path. In the repository it lives one folder up;
     on the host, `build.py` copies it next to this file.
  2. Reads web/.env (FMD Staging's keys, pasted by Mason, never committed) into the
     environment. Real environment variables win, so the host's own settings do too.
  3. Gives sample mode its own SQLite file, so the Streamlit sandbox database is
     left alone.
  4. Installs the Streamlit stand-in (see streamlit_standin.py), so the shared
     modules that say `import streamlit` load without Streamlit being installed,
     and so nothing here ever reads `.streamlit/secrets.toml`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parent
ROOT = WEB.parent

if str(WEB) not in sys.path:
    sys.path.insert(0, str(WEB))
if not (WEB / "ais_fmd").is_dir() and str(ROOT) not in sys.path:
    sys.path.insert(1, str(ROOT))


def _read_env_file() -> None:
    # Tests set AIS_FMD_WEB_ENV_FILE="" so a filled-in web/.env can never point
    # the test suite at FMD Staging.
    chosen = os.environ.get("AIS_FMD_WEB_ENV_FILE")
    path = Path(chosen) if chosen else (None if chosen == "" else WEB / ".env")
    if path is None or not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() and not name.lstrip().startswith("#") and value.strip():
            os.environ.setdefault(name.strip(), value.strip().strip('"'))


_read_env_file()

# The host's filesystem is read-only, so sample mode cannot run there; it is refused
# before any data is read (identity.current). Locally the file is created on first use.
os.environ.setdefault("AIS_FMD_SANDBOX_DB", str(WEB / ".sandbox" / "dev.db"))

if "streamlit" not in sys.modules:
    import streamlit_standin

    sys.modules["streamlit"] = streamlit_standin.MODULE
