import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "research/discovery/system_ingestion.py"


def generate(tmp_path):
    out = tmp_path / "system_registry.json"
    subprocess.run([sys.executable, str(SCRIPT), str(out)], cwd=ROOT, check=True)
    return json.loads(out.read_text(encoding="utf-8"))


def test_system_ingestion_contract(tmp_path):
    data = generate(tmp_path)
    records = data["records"]
    assert data["total_records"] == len(records)
    assert data["system_records"] == sum(1 for r in records if r["is_system"])
    assert len({r["source_id"] for r in records}) == len(records)
    assert all(r["provenance_only"] is True for r in records)
    assert all(r["executable"] is False for r in records)
    assert all(r["translation_status"] in {"PENDING_INDEPENDENT_TRANSLATION", "NOT_A_SYSTEM_RECORD"} for r in records)


def test_china_lane_is_represented(tmp_path):
    data = generate(tmp_path)
    assert any(r["family"] == "china_a_share" for r in data["records"])
