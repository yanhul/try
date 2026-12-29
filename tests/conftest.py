"""Guard: the test suite must never write to the repository's durable research state.

research/ holds the live campaign state (queue, lifecycle state, lineage, candidates).
A test that forgets to monkeypatch one module-level path silently rewrites it
(regression: test_campaign_controller pruned research/bc_queue.json).
"""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DURABLE = ROOT / "research"


def _snapshot():
    snap = {}
    for dirpath, dirnames, filenames in os.walk(DURABLE):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in filenames:
            if name.endswith((".pyc", ".pyo")):
                continue
            p = os.path.join(dirpath, name)
            st = os.stat(p)
            snap[p] = (st.st_size, st.st_mtime_ns)
    return snap


@pytest.fixture(autouse=True, scope="session")
def _durable_research_state_is_read_only():
    before = _snapshot()
    yield
    after = _snapshot()
    changed = sorted(os.path.relpath(p, ROOT) for p in set(before) | set(after) if before.get(p) != after.get(p))
    if changed:
        pytest.fail("test suite modified durable research state: " + ", ".join(changed[:20]), pytrace=False)
