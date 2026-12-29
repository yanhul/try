"""pyproject declares requires-python >= 3.10: every module must compile on the oldest available interpreter."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OLD = next((p for p in (shutil.which("python3.10"), shutil.which("python3.11")) if p), None)


def test_all_modules_compile_on_oldest_supported_python():
    if OLD is None:
        if os.environ.get("KIEMDEM_REQUIRE_DEPS") == "1":
            pytest.fail("CI must provide python3.10/3.11 for the compatibility check")
        pytest.skip("no python3.10/3.11 interpreter on this runner")
    # only this repository's own tracked modules (CI checks out other repos, e.g. aios-authority, inside the workspace)
    ls = subprocess.run(["git", "-C", str(ROOT), "ls-files", "*.py"], capture_output=True, text=True)
    if ls.returncode == 0 and ls.stdout.strip():
        files = [str(ROOT / f) for f in ls.stdout.split("\n") if f]
    else:
        files = [str(p) for p in ROOT.rglob("*.py") if ".git" not in p.parts]
    files = [f for f in files if "/cloudflare/" not in f.replace("\\", "/")]   # worker requires >= 3.13
    code = "import sys\nfor f in sys.argv[1:]:\n    compile(open(f, encoding='utf-8-sig').read(), f, 'exec')\n"
    proc = subprocess.run([OLD, "-c", code, *files], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr[-2000:]
