"""Shared synthetic-DOCX and run-directory builders for the kiem dem tests (no Drive, no real data)."""
import hashlib
import importlib
import io
import json
import os
import zipfile

import pytest

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = f'xmlns:w="{W}"'
IN_TIME = "2026-09-01T00:00:00Z"
LATE = "2026-10-01T00:00:00Z"
SLOTS = [f"U{u} L{l}" for u in range(1, 21) for l in (1, 2, 3)] + [f"R{i}" for i in range(1, 5)]


def need(mod):
    """CI sets KIEMDEM_REQUIRE_DEPS=1: a missing dependency must fail, never skip."""
    if os.environ.get("KIEMDEM_REQUIRE_DEPS") == "1":
        return importlib.import_module(mod)
    return pytest.importorskip(mod)


def r(text, color=None, strike=False):
    props = (f'<w:color w:val="{color}"/>' if color else "") + ("<w:strike/>" if strike else "")
    return f'<w:r>{"<w:rPr>" + props + "</w:rPr>" if props else ""}<w:t xml:space="preserve">{text}</w:t></w:r>'


def ins(inner, date=IN_TIME):
    return f'<w:ins w:id="1" w:author="a" w:date="{date}">{inner}</w:ins>'


def dele(text, date=IN_TIME):
    return f'<w:del w:id="2" w:author="a" w:date="{date}"><w:r><w:delText xml:space="preserve">{text}</w:delText></w:r></w:del>'


def tc(*runs, vmerge=None):
    pr = ""
    if vmerge == "restart":
        pr = '<w:tcPr><w:vMerge w:val="restart"/></w:tcPr>'
    elif vmerge == "continue":
        pr = "<w:tcPr><w:vMerge/></w:tcPr>"
    return f"<w:tc>{pr}<w:p>" + "".join(runs) + "</w:p></w:tc>"


def tr(*cells, rev=None, date=IN_TIME):
    trpr = f'<w:trPr><w:{rev} w:id="9" w:author="a" w:date="{date}"/></w:trPr>' if rev else ""
    if rev == "nodate":
        trpr = '<w:trPr><w:ins w:id="9" w:author="a"/></w:trPr>'
    return f"<w:tr>{trpr}" + "".join(cells) + "</w:tr>"


HEAD = tr(tc(r("STT")), tc(r("Hoạt động")), tc(r("Câu hỏi")))


def q(stt, act="Read.", body="cat", **kw):
    return tr(tc(r(stt)), tc(r(act)), tc(r(body)), **kw)


def tbl(*rows):
    return "<w:tbl>" + "".join(rows) + "</w:tbl>"


def heading(text):
    return f"<w:p>{r(text)}</w:p>"


def docx_bytes(body, extra=None):
    xml = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {NS}><w:body>{body}</w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", xml)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


def slot_name(slot):
    return f"G4 REVIEW {slot[1:]}_Polish.docx" if slot.startswith("R") else f"G4 {slot.replace(' ', ' ')} V1_Polish.docx"


def slot_hk(slot):
    if slot.startswith("R"):
        return "HK 1" if int(slot[1:]) <= 2 else "HK 2"
    return "HK 1" if int(slot.split()[0][1:]) <= 10 else "HK 2"


def make_corpus(tmp_path, body_for=None):
    """64 distinct DOCX + manifest (g4.json) in tmp_path. Returns (manifest_path, entries)."""
    os.makedirs(tmp_path / "g4", exist_ok=True)
    entries = []
    for i, slot in enumerate(SLOTS):
        body = (body_for or (lambda s, i: heading("Test") + tbl(HEAD, q("1", body=f"cat number {i}"))))(slot, i)
        data = docx_bytes(body)
        fid = f"id{i:03d}"
        local = tmp_path / "g4" / f"{fid}.docx"
        local.write_bytes(data)
        entries.append(dict(id=fid, name=slot_name(slot), path=f"/1. TIỂU HỌC/LỚP 4/{slot_hk(slot)}/{slot}/{slot_name(slot)}",
                            local=str(local), slot=slot, modifiedTime="2026-09-10T00:00:00Z",
                            sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                            mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    man = tmp_path / "g4.json"
    man.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    os.chmod(man, 0o600)            # truthful: a manifest/pointer is a private file (km.load_manifest refuses group/world)
    return man, entries


def make_run(tmp_path, body_for=None):
    """64-file corpus -> run.py -> verified run directory (pathlib.Path)."""
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    make_corpus(tmp_path, body_for)
    p = subprocess.run([sys.executable, str(root / "run.py")], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, p.stderr
    (run_dir,) = [d for d in (tmp_path / "runs").iterdir() if d.is_dir()]
    return run_dir


def rewrite_run(run_dir, edit_env=None, edit_manifest=None):
    """Tamper with a run, then (optionally) keep manifest_digest consistent so a later check is reached."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import kd_manifest
    env = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    if edit_manifest:
        edit_manifest(man)
        env["manifest_digest"] = kd_manifest.canonical_digest(man)
    if edit_env:
        edit_env(env)
    (run_dir / "result.json").write_text(json.dumps(env, ensure_ascii=False), encoding="utf-8")
    (run_dir / "manifest.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
