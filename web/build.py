"""
The host's build step. Not for local use.

The site imports `ais_fmd`, which lives one folder above web/ in the repository.
The host deploys web/ on its own, so this copies the package in beside app.py
before the function is bundled. boot.py prefers that copy when it exists, which is
why running this on your own machine is a mistake: the copy would shadow the real
package and go stale. (web/.gitignore ignores it, and `--clean` removes it.)

The Streamlit pages are left behind: nothing here imports them.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parent
SOURCE = WEB.parent / "ais_fmd"
TARGET = WEB / "ais_fmd"


def main() -> int:
    if TARGET.exists():
        shutil.rmtree(TARGET)
    if "--clean" in sys.argv:
        return 0
    if not SOURCE.is_dir():
        print(f"build.py: {SOURCE} is missing. The build needs the files outside web/ "
              "(project setting: Include files outside the root directory in the Build Step).")
        return 1
    shutil.copytree(SOURCE, TARGET, ignore=shutil.ignore_patterns("__pycache__", "views", "*.pyc"))
    files = sum(1 for path in TARGET.rglob("*") if path.is_file())
    print(f"build.py: copied ais_fmd ({files} files) into web/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
