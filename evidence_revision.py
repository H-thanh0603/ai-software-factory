"""Read the exact clean source revision without copying metadata or credentials."""
import re
import subprocess
from pathlib import Path

_ROOT=Path(__file__).resolve().parent
_SHA=re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")

def source_revision():
    try:
        def git(*args):
            return subprocess.run(["git","-C",str(_ROOT),*args],text=True,capture_output=True,check=True,timeout=5).stdout.strip()
        if Path(git("rev-parse","--show-toplevel")).resolve()!=_ROOT:
            return None
        git("diff","HEAD","--quiet","--")
        value=git("rev-parse","HEAD")
        return value if _SHA.fullmatch(value) else None
    except (OSError,subprocess.SubprocessError):
        return None
