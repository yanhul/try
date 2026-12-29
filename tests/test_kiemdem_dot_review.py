"""Regression tests for the independent (Dot) review of fix/kiemdem-audit-20261229 @ cfe92d7e.

P1-1 row revisions (w:trPr/w:ins|w:del), P1-2 STT/header/continuation at the deadline,
P1-3 integrity of the 64-DOCX pipeline, P2 exclusive deadline, P2 bounded ZIP reader.
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path[:0] = [str(ROOT), str(TESTS)]
from kiemdem_fixtures import (HEAD, IN_TIME, LATE, SLOTS, dele, docx_bytes, heading, ins, make_corpus, need, q,  # noqa: E402
                              r, tbl, tc, tr)

need("lxml")
import kd  # noqa: E402


def analyze(body, **kw):
    import tempfile
    with tempfile.TemporaryDirectory() as d:          # path input works on baseline and on the fix
        p = os.path.join(d, "t.docx")
        with open(p, "wb") as fh:
            fh.write(docx_bytes(body, **kw))
        return kd.analyze(p)


def groups(res):
    return [(x["stt"], x["group"]) for x in res["questions"]]


def counted(res):
    return [t["counted"] for t in res["tables"]]


def flags(res):
    return [f for x in res["questions"] for f in x["flags"]]


T = lambda *rows: heading("Test") + tbl(HEAD, *rows)  # noqa: E731


# ---------------- P1-1 row revision matrix ----------------

def test_row_inserted_after_deadline_does_not_exist():
    res = analyze(T(q("1"), q("2", body="dog", rev="ins", date=LATE)))
    assert groups(res) == [("1", "KHÔNG SỬA")] and counted(res) == [1]


def test_row_inserted_in_time_is_new_content():
    res = analyze(T(q("1"), q("2", body="a whole new question", rev="ins", date=IN_TIME)))
    assert groups(res)[1] == ("2", "MỚI")


def test_row_inserted_without_date_is_new_and_flagged():
    res = analyze(T(q("1"), q("2", body="a whole new question", rev="nodate")))
    assert groups(res)[1][1] == "MỚI"
    assert any("không có ngày" in f for f in res["questions"][1]["flags"])


def test_row_deleted_in_time_is_a_dropped_record_not_counted():
    res = analyze(T(q("1"), q("2", body="dog", rev="del", date=IN_TIME)))
    assert groups(res) == [("1", "KHÔNG SỬA"), ("2", "BỎ")] and counted(res) == [1]


def test_row_deleted_after_deadline_is_restored_and_run_rules_apply():
    res = analyze(T(q("1"), q("2", body="dog", rev="del", date=LATE)))
    assert groups(res) == [("1", "KHÔNG SỬA"), ("2", "KHÔNG SỬA")]
    coloured = tr(tc(r("2")), tc(r("Read.")), tc(r("dog"), r(" and a cat", color="9900ff")), rev="del", date=LATE)
    assert analyze(T(q("1"), coloured))["questions"][1]["group"] == "SỬA Text"


def test_run_inserted_in_time_inside_row_deleted_in_time_is_gone():
    row = tr(tc(r("2")), tc(r("Read.")), tc(ins(r("new words"))), rev="del", date=IN_TIME)
    assert groups(analyze(T(q("1"), row)))[1] == ("2", "BỎ")


def test_conflicting_row_and_run_revisions_are_flagged():
    row = tr(tc(r("2")), tc(r("Read.")), tc(dele("dog", date=LATE)), rev="del", date=IN_TIME)
    res = analyze(T(q("1"), row))
    assert any("mâu thuẫn" in f or "không có ngày" in f for f in flags(res))


def test_header_row_inserted_after_deadline_is_not_a_header():
    late_head = tr(tc(r("STT")), tc(r("Hoạt động")), tc(r("Câu hỏi")), rev="ins", date=LATE)
    res = analyze(heading("Test") + tbl(late_head, q("1"), q("2")))
    assert res["questions"] == []
    assert any("không nhận diện" in n for n in res["file_notes"])


def test_header_text_deleted_in_time_is_not_a_header():
    gone_head = tr(tc(dele("STT")), tc(dele("Hoạt động")), tc(dele("Câu hỏi")))
    res = analyze(heading("Test") + tbl(gone_head, q("1")))
    assert res["questions"] == []


def test_late_row_in_layout_table_is_ignored():
    inner = heading("Game") + tbl(HEAD, q("1"))
    layout = "<w:tbl>" + tr(tc(r("x")), rev=None) + tr("<w:tc>" + inner + "</w:tc>", rev="ins", date=LATE) + "</w:tbl>"
    res = analyze(T(q("1")) + layout)
    assert [x["comp"] for x in res["questions"]] == ["Test"]


def test_image_in_late_row_is_not_counted():
    late_img = tr(tc(r("2")), tc(r("Look.")), "<w:tc><w:p><w:r><w:drawing/></w:r></w:p></w:tc>", rev="ins", date=LATE)
    res = analyze(T(q("1"), late_img))
    assert groups(res) == [("1", "KHÔNG SỬA")]


def test_vmerge_anchor_in_absent_row_does_not_seed():
    late_anchor = tr(tc(r("1")), tc(r("Choose."), vmerge="restart"), tc(r("cat")), rev="ins", date=LATE)
    follower = tr(tc(r("2")), tc(vmerge="continue"), tc(r("dog")))
    res = analyze(T(late_anchor, follower))
    assert [x["stt"] for x in res["questions"]] == ["2"]
    assert res["questions"][0]["act"] == ""


def test_vmerge_inside_one_question_is_not_counted_twice():
    row1 = tr(tc(r("1")), tc(r("Choose."), vmerge="restart"), tc(r("cat")))
    row2 = tr(tc(), tc(vmerge="continue"), tc(r("dog")))
    res = analyze(T(row1, row2))
    assert [x["act"] for x in res["questions"]] == ["Choose."]


# ---------------- P1-2 STT / header / continuation at the deadline ----------------

def test_late_stt_on_continuation_row_creates_no_phantom_question():
    cont = tr(tc(ins(r("2"), date=LATE)), tc(), tc(r("more of q1")))
    res = analyze(T(q("1"), cont))
    assert [x["stt"] for x in res["questions"]] == ["1"] and counted(res) == [1]


@pytest.mark.parametrize("date,expect", [(IN_TIME, "6"), (LATE, "5")])
def test_replaced_stt_uses_number_visible_at_deadline(date, expect):
    row = tr(tc(dele("5", date=date), ins(r("6"), date=date)), tc(r("Read.")), tc(r("cat")))
    assert analyze(T(row))["questions"][0]["stt"] == expect


def test_deleted_stt_with_live_content_is_flagged():
    row = tr(tc(dele("3")), tc(r("Read.")), tc(r("cat")))
    res = analyze(T(q("1"), q("2"), row))
    assert len(res["questions"]) == 3
    assert any("STT bị gạch" in f for f in res["questions"][2]["flags"])


def test_deleted_stt_with_deleted_content_is_dropped_record():
    row = tr(tc(dele("3")), tc(dele("Read.")), tc(dele("cat")))
    res = analyze(T(q("1"), q("2"), row))
    assert groups(res)[2] == ("3", "BỎ") and counted(res) == [2]


def test_split_table_with_late_stt_on_first_row_is_not_a_phantom_continuation():
    second = tbl(tr(tc(ins(r("3"), date=LATE)), tc(r("Read.")), tc(r("tail"))))
    res = analyze(T(q("1"), q("2")) + second)
    assert [x["stt"] for x in res["questions"]] == ["1", "2"]


def test_split_table_continuation_uses_live_stt():
    second = tbl(tr(tc(dele("9"), r("3")), tc(r("Read.")), tc(r("tail"))))
    res = analyze(T(q("1"), q("2")) + second)
    assert [x["stt"] for x in res["questions"]] == ["1", "2", "3"] and counted(res) == [3]


# ---------------- P2 deadline: end of 15/09 Vietnam time, cutoff exclusive ----------------

@pytest.mark.parametrize("date,state", [
    ("2026-09-15T23:59:59.900+07:00", "new"),     # was wrongly 'late' at cfe92d7e (owner decision = whole day)
    ("2026-09-15T16:59:59.999Z", "new"),
    ("2026-09-15T11:59:59-05:00", "new"),
    ("2026-09-16T00:00:00+07:00", None),          # cutoff itself is excluded (late = >= cutoff)
    ("2026-09-15T17:00:00Z", None),
    ("2026-09-15T12:00:00-05:00", None),
])
def test_cutoff_is_exclusive_and_timezone_equivalent(date, state):
    ri = dict(t="x", color=None, strike=False, hl=None, img=False, nimg=0, ins=date, dl=None)
    assert kd.classify_run(ri)[0] == state


# ---------------- P2 bounded ZIP / DOCX reader ----------------

try:
    import kd_zip  # noqa: E402
except ImportError:          # baseline cfe92d7e has no bounded reader: zip tests must fail there, not abort collection
    kd_zip = None

SMALL = dict(xml_entry=2000, docx=4000, total=6000, entries=8)


def zbytes(files, method=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in files:
            z.writestr(name, data)
    return bytearray(buf.getvalue())


def doc(n=10):
    return f'<w:document xmlns:w="{kd.W}"><w:body>{"a" * n}</w:body></w:document>'.encode()


def rd(data, **lim):
    return kd_zip.read_docx(bytes(data), limits=dict(SMALL, **lim))


def test_valid_docx_reads_wanted_parts_only():
    parts = rd(zbytes([("word/document.xml", doc()), ("word/media/a.png", b"x" * 100)]))
    assert set(parts) == {"word/document.xml"}


@pytest.mark.parametrize("files,msg", [
    ([("word/document.xml", doc(2500))], "XML"),                                         # one XML entry too big
    ([("word/document.xml", doc()), ("word/media/a.bin", os.urandom(1000)), ("word/media/b.bin", os.urandom(1000)),
      ("word/media/c.bin", os.urandom(1000)), ("word/media/d.bin", os.urandom(1000))], "docx|tổng|total"),
    ([("word/document.xml", doc())] + [(f"word/m{i}.xml", b"<a/>") for i in range(9)], "entries|mục"),
])
def test_limits_are_enforced(files, msg):
    with pytest.raises(kd_zip.DocxError, match=msg):
        rd(zbytes(files))


def test_highly_compressible_archive_hits_expanded_total():
    data = zbytes([("word/document.xml", doc()), ("word/media/z.bin", b"\0" * 7000)])
    assert len(data) < SMALL["docx"]
    with pytest.raises(kd_zip.DocxError):
        rd(data)


def test_duplicate_entry_names_rejected():
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        data = zbytes([("word/document.xml", doc()), ("word/document.xml", doc(20))])
    with pytest.raises(kd_zip.DocxError, match="trùng|duplicate"):
        rd(data)


def _set_flag(data, bit):
    # set a general-purpose flag bit in every local and central header
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = data.find(sig)
        while i != -1:
            data[i + off] |= bit
            i = data.find(sig, i + 4)
    return data


def test_encrypted_entry_rejected():
    with pytest.raises(kd_zip.DocxError, match="mã hoá|encrypt"):
        rd(_set_flag(zbytes([("word/document.xml", doc())]), 0x1))


@pytest.mark.parametrize("mangle", ["garbage", "truncated", "crc"])
def test_malformed_truncated_or_corrupt_rejected(mangle):
    data = zbytes([("word/document.xml", doc(200))], method=zipfile.ZIP_STORED)
    if mangle == "garbage":
        data = bytearray(b"not a zip at all")
    elif mangle == "truncated":
        data = data[: len(data) // 2]
    else:
        i = data.find(b"aaaa")
        data[i] = ord("b")
    with pytest.raises(kd_zip.DocxError):
        rd(data)


def test_actual_stream_longer_than_declared_is_rejected():
    data = zbytes([("word/document.xml", doc(200))], method=zipfile.ZIP_STORED)
    # lie in the central directory: declare a smaller uncompressed size
    c = data.find(b"PK\x01\x02")
    real = int.from_bytes(data[c + 24:c + 28], "little")
    data[c + 24:c + 28] = (real - 50).to_bytes(4, "little")
    with pytest.raises(kd_zip.DocxError):
        rd(data)


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5", ""])
def test_invalid_limit_config_is_rejected(value, monkeypatch):
    monkeypatch.setenv("KD_MAX_XML_BYTES", value)
    if value == "":
        assert kd_zip.limits()["xml_entry"] == kd_zip.DEFAULTS["xml_entry"]   # unset/empty -> default
    else:
        with pytest.raises(kd_zip.DocxError):
            kd_zip.limits()


def test_limits_are_on_by_default(monkeypatch):
    for k in ("KD_MAX_XML_BYTES", "KD_MAX_DOCX_BYTES", "KD_MAX_TOTAL_BYTES", "KD_MAX_ENTRIES"):
        monkeypatch.delenv(k, raising=False)
    assert kd_zip.limits() == kd_zip.DEFAULTS
    assert all(v > 0 for v in kd_zip.DEFAULTS.values())


def test_xxe_protection_still_on():
    body = '<!DOCTYPE w:document [<!ENTITY x "y">]>'
    data = docx_bytes(heading("Test"))
    z = zipfile.ZipFile(io.BytesIO(data))
    xml = z.read("word/document.xml").decode().replace("<w:document", body + "<w:document", 1)
    with pytest.raises(ValueError):
        kd.analyze(bytes(zbytes([("word/document.xml", xml.encode())])))


# ---------------- P1-3 integrity of the 64-DOCX pipeline ----------------

need("openpyxl")


def run_py(cwd, *args, opt=False):
    cmd = [sys.executable] + (["-O"] if opt else []) + [str(ROOT / "run.py"), *args]
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8")


def xl_py(cwd, *args):
    return subprocess.run([sys.executable, str(ROOT / "xl.py"), *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")


def run_dirs(tmp_path):
    base = tmp_path / "runs"
    return sorted(p for p in base.iterdir() if p.is_dir()) if base.exists() else []


def test_64_distinct_docx_end_to_end_totals_from_that_run(tmp_path):
    from openpyxl import load_workbook
    edited = lambda s, i: heading("Test") + tbl(HEAD, q("1", body=f"cat {i}"), tr(tc(r("2")), tc(r("Read.")), tc(r(f"dog {i}"), r(" plus", color="9900ff"))))  # noqa: E731
    make_corpus(tmp_path, edited)
    p = run_py(tmp_path)
    assert p.returncode == 0, p.stderr
    (rd_,) = run_dirs(tmp_path)
    env = json.loads((rd_ / "result.json").read_text(encoding="utf-8"))
    assert env["status"] == "complete" and env["run_id"] == rd_.name and len(env["results"]) == 64
    assert {x["slot"] for x in env["results"]} == set(SLOTS)
    p = xl_py(tmp_path, str(rd_), str(tmp_path / "o.xlsx"))
    assert p.returncode == 0, p.stderr
    wb = load_workbook(tmp_path / "o.xlsx")
    total = [row for row in wb["Theo Unit"].iter_rows(values_only=True) if row[1] == "TỔNG LỚP 4"][0]
    assert total[2:4] == (128, 64)                        # 64 files x 2 questions, one edited per file
    assert wb["Run"]["B1"].value == rd_.name


@pytest.mark.parametrize("break_it,msg", [
    (lambda e, t: e[5].update(id=e[4]["id"]), "id"),
    (lambda e, t: e[5].update(path=e[4]["path"]), "path"),
    (lambda e, t: e[5].update(local=e[4]["local"]), "local|alias"),
    (lambda e, t: (os.remove(e[5]["local"]), os.link(e[4]["local"], e[5]["local"])), "alias|inode|hash|sha"),
    (lambda e, t: e[7].update(sha256="0" * 64), "sha256"),
    (lambda e, t: e[9].update(name="G4 U9 L9 V1_Polish.docx"), "slot"),
    (lambda e, t: e[9].update(path=e[9]["path"].replace("HK 1", "HKI")), "HK"),
    (lambda e, t: e.pop(), "64|slot"),
    (lambda e, t: e[3].pop("sha256"), "sha256|schema"),
])
def test_manifest_defects_stop_the_run(tmp_path, break_it, msg):
    man, entries = make_corpus(tmp_path)
    break_it(entries, tmp_path)
    man.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    p = run_py(tmp_path)
    assert p.returncode != 0
    assert __import__("re").search(msg, p.stderr, __import__("re").I), p.stderr[-500:]
    assert not any((d / "result.json").exists() for d in run_dirs(tmp_path))


def test_same_bytes_under_two_ids_needs_verification(tmp_path):
    man, entries = make_corpus(tmp_path)
    Path(entries[6]["local"]).write_bytes(Path(entries[5]["local"]).read_bytes())
    entries[6].update(sha256=entries[5]["sha256"], size=entries[5]["size"])
    man.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    p = run_py(tmp_path)
    assert p.returncode != 0 and "xác minh" in p.stderr


def test_analysis_uses_the_validated_snapshot(tmp_path, monkeypatch):
    import kd_manifest
    man, entries = make_corpus(tmp_path)
    loaded = kd_manifest.load_manifest(man)
    data = kd_manifest.snapshot(loaded[0])
    Path(entries[0]["local"]).write_bytes(b"swapped after validation")
    assert hashlib.sha256(data).hexdigest() == entries[0]["sha256"]
    assert kd.analyze(data)["questions"]


def test_bytes_changed_after_manifest_is_rejected(tmp_path):
    man, entries = make_corpus(tmp_path)
    Path(entries[10]["local"]).write_bytes(Path(entries[10]["local"]).read_bytes() + b"\0")
    p = run_py(tmp_path)
    assert p.returncode != 0 and "sha256" in p.stderr.lower()


def test_failed_run_leaves_no_result_and_xl_refuses(tmp_path):
    man, entries = make_corpus(tmp_path)
    assert run_py(tmp_path).returncode == 0
    (good,) = run_dirs(tmp_path)
    Path(entries[2]["local"]).write_bytes(b"corrupt")
    entries[2].update(sha256=hashlib.sha256(b"corrupt").hexdigest(), size=7)
    man.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    assert run_py(tmp_path).returncode != 0
    bad = [d for d in run_dirs(tmp_path) if d != good][0]
    assert not (bad / "result.json").exists() and (bad / "FAILED.json").exists()
    assert xl_py(tmp_path, str(bad), str(tmp_path / "x.xlsx")).returncode != 0
    assert not (tmp_path / "x.xlsx").exists()
    assert (good / "result.json").exists()            # the earlier run is untouched


@pytest.mark.parametrize("tamper,msg", [
    (lambda env, man: env.update(run_id="other"), "run_id"),
    (lambda env, man: env.update(status="running"), "status"),
    (lambda env, man: env.update(schema="x"), "schema"),
    (lambda env, man: man[0].update(sha256="1" * 64), "manifest"),
    (lambda env, man: env["results"][3].update(sha256="2" * 64), "sha256"),
    (lambda env, man: env["results"].pop(), "64|slot"),
    (lambda env, man: env["results"][1]["questions"][0].update(qid=env["results"][0]["questions"][0]["qid"]), "qid|ID"),
    (lambda env, man: env["results"][1]["questions"][0].update(group="XYZ"), "group|phân loại"),
])
def test_xl_refuses_inconsistent_run(tmp_path, tamper, msg):
    make_corpus(tmp_path)
    assert run_py(tmp_path).returncode == 0
    (d,) = run_dirs(tmp_path)
    env = json.loads((d / "result.json").read_text(encoding="utf-8"))
    man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    tamper(env, man)
    (d / "result.json").write_text(json.dumps(env, ensure_ascii=False), encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
    p = xl_py(tmp_path, str(d), str(tmp_path / "x.xlsx"))
    assert p.returncode != 0 and __import__("re").search(msg, p.stderr, __import__("re").I), p.stderr[-400:]
    assert not (tmp_path / "x.xlsx").exists()


def test_mixed_run_results_are_refused(tmp_path):
    make_corpus(tmp_path)
    assert run_py(tmp_path).returncode == 0
    make_corpus(tmp_path, lambda s, i: heading("Test") + tbl(HEAD, q("1", body=f"other {i}")))
    assert run_py(tmp_path).returncode == 0
    a, b = run_dirs(tmp_path)
    (a / "manifest.json").write_bytes((b / "manifest.json").read_bytes())
    p = xl_py(tmp_path, str(a), str(tmp_path / "x.xlsx"))
    assert p.returncode != 0 and "manifest" in p.stderr.lower()


def test_interrupted_write_leaves_no_partial_file(tmp_path, monkeypatch):
    import kd_manifest
    target = tmp_path / "out.json"
    target.write_text('{"old": true}', encoding="utf-8")

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(kd_manifest.os, "replace", boom)
    with pytest.raises(OSError):
        kd_manifest.atomic_write_json(target, {"new": True})
    assert json.loads(target.read_text(encoding="utf-8")) == {"old": True}
    assert [p.name for p in tmp_path.iterdir()] == ["out.json"]


def test_run_is_fail_closed_under_python_O(tmp_path):
    man, entries = make_corpus(tmp_path)
    entries[5]["id"] = entries[4]["id"]
    man.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    assert run_py(tmp_path, opt=True).returncode != 0


# ---------------- dl.py: version check before/after, staging, atomic publish ----------------

import dl  # noqa: E402
from kiemdem_fixtures import slot_hk, slot_name  # noqa: E402


class FakeDrive:
    def __init__(self, meta):
        self.meta = meta

    def files(self):
        return self

    def get(self, fileId, **kw):
        m = dict(self.meta[fileId])
        return type("Req", (), {"execute": lambda self_: m})()


def listing():
    fs, blobs = [], {}
    for i, s in enumerate(SLOTS):
        fid = f"d{i:03d}"
        fs.append(dict(id=fid, name=slot_name(s), path=f"/1. TIỂU HỌC/LỚP 4/{slot_hk(s)}/{slot_name(s)}",
                       mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                       modifiedTime="2026-09-10T00:00:00Z", version="100"))      # truthful: listing carries Drive version
        blobs[fid] = docx_bytes(heading("Test") + tbl(HEAD, q("1", body=f"cat {i}")))
    # md5Checksum = real md5 of the bytes (dl.py now verifies Drive md5 when Drive provides one)
    # truthful fake Drive metadata: id, mimeType and size of the binary DOCX are bound too (dl.version checks them)
    meta = {f["id"]: {"id": f["id"], "mimeType": f["mimeType"], "version": f["version"], "modifiedTime": f["modifiedTime"],
                      "md5Checksum": hashlib.md5(blobs[f["id"]]).hexdigest(), "size": str(len(blobs[f["id"]]))} for f in fs}
    return fs, blobs, meta


def build(tmp_path, fs, blobs, drive, hook=None):
    # fetch now runs inside dl's supervised download worker process, so a closure list in this process would stay
    # empty: the fetched ids come from dl.build(report=...), recorded by the parent ('fetch' vs 'cache').
    report = []

    def fetch(d, f, cap):
        if hook:
            hook(d, f)
        return blobs[f["id"]]
    entries = dl.build(drive, fs, out_dir=str(tmp_path / "g4"), manifest=str(tmp_path / "g4.json"), fetch=fetch, report=report)
    return entries, [i for i, src in report if src == "fetch"]


def test_dl_builds_manifest_that_run_accepts(tmp_path):
    fs, blobs, meta = listing()
    entries, calls = build(tmp_path, fs, blobs, FakeDrive(meta))
    assert len(entries) == 64 and len(calls) == 64
    assert run_py(tmp_path).returncode == 0
    assert not [p for p in (tmp_path / "g4").iterdir() if p.name.startswith(".staging")]
    _, calls2 = build(tmp_path, fs, blobs, FakeDrive(meta))       # cache by modifiedTime + sha256
    assert calls2 == []


def test_dl_source_changed_during_download_publishes_nothing(tmp_path):
    fs, blobs, meta = listing()
    def bump(d, f):
        if f["id"] == "d030":
            d.meta["d030"]["modifiedTime"] = "2026-09-11T00:00:00Z"
    with pytest.raises(Exception, match="đổi"):
        build(tmp_path, fs, blobs, FakeDrive(meta), hook=bump)
    assert not (tmp_path / "g4.json").exists()
    assert not [p for p in (tmp_path / "g4").iterdir() if p.suffix == ".docx"]


def test_dl_stale_listing_is_refused(tmp_path):
    fs, blobs, meta = listing()
    meta["d005"]["modifiedTime"] = "2026-09-12T00:00:00Z"
    with pytest.raises(Exception, match="modifiedTime"):
        build(tmp_path, fs, blobs, FakeDrive(meta))


@pytest.mark.parametrize("bad", [b"not a zip", b"PK\x03\x04truncated"])
def test_dl_corrupt_download_keeps_previous_manifest(tmp_path, bad):
    fs, blobs, meta = listing()
    build(tmp_path, fs, blobs, FakeDrive(meta))
    before = (tmp_path / "g4.json").read_bytes()
    blobs["d010"] = bad
    meta["d010"]["modifiedTime"] = fs[10]["modifiedTime"] = "2026-09-13T00:00:00Z"
    meta["d010"]["md5Checksum"] = hashlib.md5(bad).hexdigest()       # Drive reports the md5 of the (corrupt) bytes
    meta["d010"]["size"] = str(len(bad))
    with pytest.raises(kd_zip.DocxError):
        build(tmp_path, fs, blobs, FakeDrive(meta))
    assert (tmp_path / "g4.json").read_bytes() == before


def test_dl_duplicate_drive_content_is_refused(tmp_path):
    fs, blobs, meta = listing()
    blobs["d007"] = blobs["d006"]
    meta["d007"]["md5Checksum"] = meta["d006"]["md5Checksum"]
    meta["d007"]["size"] = meta["d006"]["size"]
    with pytest.raises(Exception, match="xác minh"):
        build(tmp_path, fs, blobs, FakeDrive(meta))
    assert not (tmp_path / "g4.json").exists()
