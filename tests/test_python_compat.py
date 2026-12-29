"""pyproject declares requires-python >= 3.10: every module must compile on the oldest available interpreter."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OLD = next((p for p in (shutil.which("python3.10"), shutil.which("python3.11")) if p), None)


@pytest.mark.skipif(OLD is None, reason="no python3.10/3.11 interpreter on this runner")
def test_all_modules_compile_on_oldest_supported_python():
    files = [str(p) for p in ROOT.rglob("*.py") if ".git" not in p.parts and "cloudflare" not in p.parts]
    code = "import sys\nfor f in sys.argv[1:]:\n    compile(open(f, encoding='utf-8-sig').read(), f, 'exec')\n"
    proc = subprocess.run([OLD, "-c", code, *files], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr[-2000:]
