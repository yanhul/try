"""Dot review round 2 on fix/kiemdem-audit-20261229 @ 7a9074d2.

G1 deleted rows resurrected through vMerge, G2 Excel/run integrity (immutable run, re-analysis),
G3 atomic download generations, G4 strict slot/HK parsing, G5 repo hygiene + resource bounds.
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path[:0] = [str(ROOT), str(TESTS)]
from kiemdem_fixtures import (HEAD, IN_TIME, LATE, SLOTS, docx_bytes, heading, make_corpus, make_run, need, q,  # noqa: E402
                              r, slot_hk, slot_name, tbl, tc, tr)

need("lxml")
need("openpyxl")
import kd  # noqa: E402
import kd_manifest as km  # noqa: E402


def analyze(body):
    return kd.analyze(docx_bytes(body))


def groups(res):
    return [(x["stt"], x["group"]) for x in res["questions"]]


def counted(res):
    return [t["counted"] for t in res["tables"]]


# ---------------- G1: a deleted row is never resurrected by a live vMerge anchor ----------------

def anchor_row(stt="1", body="cat", **kw):
    return tr(tc(r(stt)), tc(r("Choose."), vmerge="restart"), tc(r(body)), **kw)


def follower(stt="2", body="dog", **kw):
    return tr(tc(r(stt)), tc(vmerge="continue"), tc(r(body)), **kw)


def T(*rows):
    return heading("Test") + tbl(HEAD, *rows)


def test_deleted_row_does_not_inherit_live_anchor():
    res = analyze(T(anchor_row(), follower(rev="del", date=IN_TIME)))
    assert groups(res) == [("1", "KHÔNG SỬA"), ("2", "BỎ")] and counted(res) == [1]


def test_row_deleted_after_deadline_is_live_and_inherits():
    res = analyze(T(anchor_row(), follower(rev="del", date=LATE)))
    assert groups(res) == [("1", "KHÔNG SỬA"), ("2", "KHÔNG SỬA")]
    assert res["questions"][1]["act"] == "Choose."


def test_deleted_anchor_row_does_not_feed_live_follower():
    res = analyze(T(anchor_row(rev="del", date=IN_TIME), follower()))
    assert groups(res) == [("1", "BỎ"), ("2", "KHÔNG SỬA")]
    assert res["questions"][1]["act"] == ""


def test_deleted_continuation_row_without_stt_is_an_edit_of_its_question():
    cont = tr(tc(), tc(vmerge="continue"), tc(r("extra line")), rev="del", date=IN_TIME)
    res = analyze(T(anchor_row(), cont))
    assert groups(res) == [("1", "SỬA Text")]
    assert res["questions"][0]["act"] == "Choose."          # anchor counted once


def test_ancestor_layout_row_deleted_drops_nested_questions():
    inner = heading("Game") + tbl(HEAD, q("1"))
    layout = "<w:tbl>" + tr("<w:tc>" + inner + "</w:tc>", rev="del", date=IN_TIME) + "</w:tbl>"
    res = analyze(T(q("1")) + layout)
    # the "Game" heading is deleted too, so at the deadline the dropped records sit under the live context ("Test")
    assert [(x["comp"], x["group"]) for x in res["questions"]] == [("Test", "KHÔNG SỬA"), ("Test", "BỎ")]
    assert counted(res) == [1, 0]


def test_od8_unchanged_for_live_rows():
    res = analyze(T(anchor_row(), follower(), follower(stt="3", body="bird")))
    assert [x["act"] for x in res["questions"]] == ["Choose."] * 3


# ---------------- G2: Excel only from a complete, independently verified run ----------------

def xl(run_dir, out, opt=False):
    cmd = [sys.executable] + (["-O"] if opt else []) + [str(ROOT / "xl.py"), str(run_dir), str(out)]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")


def load(run_dir, name="result.json"):
    return json.loads((run_dir / name).read_text(encoding="utf-8"))


def save(run_dir, obj, name="result.json"):
    (run_dir / name).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def reseal(run_dir):
    """An attacker who recomputes every self-hash in the run: must still be caught (re-analysis)."""
    env = load(run_dir)
    marker_path = run_dir / "COMPLETE.json"
    if marker_path.exists():
        m = load(run_dir, "COMPLETE.json")
        if hasattr(km, "result_digest"):
            m["result_digest"] = km.result_digest(env)
            m["env_digest"] = km.env_digest(env)
        save(run_dir, m, "COMPLETE.json")


TAMPERS = {
    "code_sha": lambda e: e.update(code_sha="fabricated"),
    "config": lambda e: e.update(config={}),
    "n_files": lambda e: e.update(n_files=0),
    "modified": lambda e: e["results"][0].update(modified="fabricated"),
    "drop_all_questions": lambda e: e["results"][0].update(questions=[]),
    "drop_middle_question": lambda e: e["results"][5]["questions"].pop(1),
    "forged_qid": lambda e: e["results"][2]["questions"][0].update(qid="U1 L1|Test|9|1"),
    "group_changed": lambda e: e["results"][3]["questions"][1].update(group="MỚI"),
    "tool_version": lambda e: e["config"].update(tool_versions={"python": "0.0"}),
    "extra_field": lambda e: e.update(note="hi"),
    "multi": lambda e: (e.update(code_sha="x", n_files=63), e["results"][0].update(modified="y")),
}


@pytest.fixture(scope="module")
def good_run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("g2")
    edited = lambda s, i: T(q("1", body=f"cat {i}"), tr(tc(r("2")), tc(r("Read.")), tc(r(f"dog {i}"), r(" plus", color="9900ff"))))  # noqa: E731
    run_dir = make_run(tmp, edited)
    return tmp, run_dir


def fresh_copy(good_run, tmp_path):
    import shutil
    tmp, run_dir = good_run
    dst = tmp_path / "runs" / run_dir.name
    shutil.copytree(run_dir, dst, symlinks=True)
    return dst


def test_valid_run_still_produces_workbook(good_run, tmp_path):
    from openpyxl import load_workbook
    d = fresh_copy(good_run, tmp_path)
    p = xl(d, tmp_path / "o.xlsx")
    assert p.returncode == 0, p.stderr
    run = {row[0]: row[1] for row in load_workbook(tmp_path / "o.xlsx")["Run"].iter_rows(values_only=True)}
    assert run["run_id"] == d.name and run.get("result_digest") and run.get("code_sha")


@pytest.mark.parametrize("name", sorted(TAMPERS))
@pytest.mark.parametrize("resealed", [False, True])
def test_tampered_run_is_refused_and_old_workbook_kept(good_run, tmp_path, name, resealed):
    d = fresh_copy(good_run, tmp_path)
    out = tmp_path / "o.xlsx"
    out.write_bytes(b"previous workbook")
    env = load(d)
    TAMPERS[name](env)
    save(d, env)
    if resealed:
        reseal(d)
    p = xl(d, out)
    assert p.returncode != 0, f"{name} accepted"
    assert out.read_bytes() == b"previous workbook"


def test_manifest_from_another_run_is_refused(good_run, tmp_path):
    d = fresh_copy(good_run, tmp_path)
    man = load(d, "manifest.json")
    man[0]["modifiedTime"] = "2026-09-11T00:00:00Z"
    save(d, man, "manifest.json")
    reseal(d)
    assert xl(d, tmp_path / "o.xlsx").returncode != 0


def test_missing_complete_marker_is_refused(good_run, tmp_path):
    d = fresh_copy(good_run, tmp_path)
    if (d / "COMPLETE.json").exists():
        (d / "COMPLETE.json").unlink()
    assert xl(d, tmp_path / "o.xlsx").returncode != 0


def test_input_snapshot_swapped_is_refused(good_run, tmp_path):
    d = fresh_copy(good_run, tmp_path)
    inputs = sorted((d / "inputs").glob("*.docx")) if (d / "inputs").exists() else []
    assert inputs, "run must pin its validated input bytes"
    other = inputs[1].read_bytes()
    os.remove(inputs[0])
    inputs[0].write_bytes(other)
    assert xl(d, tmp_path / "o.xlsx").returncode != 0


def test_crash_while_saving_keeps_old_workbook(good_run, tmp_path):
    d = fresh_copy(good_run, tmp_path)
    out = tmp_path / "o.xlsx"
    out.write_bytes(b"previous workbook")
    code = ("import os,sys,runpy; os.replace=lambda *a,**k: (_ for _ in ()).throw(OSError('crash'));"
            f"sys.argv=['xl.py',{str(d)!r},{str(out)!r}]; runpy.run_path({str(ROOT / 'xl.py')!r}, run_name='__main__')")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert p.returncode != 0
    assert out.read_bytes() == b"previous workbook"
    assert [x.name for x in tmp_path.iterdir() if x.name.startswith(".xl.")] == []


# ---------------- G3: atomic download generations ----------------

import dl  # noqa: E402


class FakeDrive:
    def __init__(self, meta):
        self.meta = meta

    def files(self):
        return self

    def get(self, fileId, **kw):
        m = dict(self.meta[fileId])
        return type("Req", (), {"execute": lambda self_: m})()


def listing(version="v1"):
    fs, blobs, meta = [], {}, {}
    for i, s in enumerate(SLOTS):
        fid = f"d{i:03d}"
        fs.append(dict(id=fid, name=slot_name(s), path=f"/1. TIỂU HỌC/LỚP 4/{slot_hk(s)}/{slot_name(s)}",
                       mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                       modifiedTime=f"2026-09-10T00:00:0{1 if version == 'v1' else 2}Z"))
        blobs[fid] = docx_bytes(T(q("1", body=f"cat {i} {version}")))
        fs[-1]["version"] = "100" if version == "v1" else "101"                                  # truthful Drive version
        meta[fid] = {"id": fid, "mimeType": fs[-1]["mimeType"], "version": fs[-1]["version"], "modifiedTime": fs[-1]["modifiedTime"],   # truthful fake
                     "md5Checksum": hashlib.md5(blobs[fid]).hexdigest(), "size": str(len(blobs[fid]))}
    return fs, blobs, meta


def build(tmp_path, fs, blobs, drive, hook=None, report=None):
    def fetch(d, f, cap):
        if hook:
            hook(f)
        return blobs[f["id"]]
    return dl.build(drive, fs, out_dir=str(tmp_path / "g4"), manifest=str(tmp_path / "g4.json"), fetch=fetch, report=report)


def manifest_is_consistent(tmp_path):
    entries = km.load_manifest(tmp_path / "g4.json")
    for e in entries:
        km.snapshot(e)                      # every entry's bytes still match its hash
    return entries


def test_failure_at_any_publish_step_keeps_old_manifest_consistent(tmp_path, monkeypatch):
    """Inject OSError at the k-th os.replace/os.rename of the second build, for every k, until it succeeds."""
    fs, blobs, meta = listing("v1")
    build(tmp_path, fs, blobs, FakeDrive(meta))
    fs2, blobs2, meta2 = listing("v2")
    real_replace, real_rename = os.replace, os.rename
    k, succeeded = 0, False
    while not succeeded and k < 50:
        k += 1
        old = (tmp_path / "g4.json").read_bytes()
        calls = {"n": 0}

        def flaky(real, calls=calls, k=k):
            def f(a, b, *x, **y):
                calls["n"] += 1
                if calls["n"] == k:
                    raise OSError("ENOSPC")
                return real(a, b, *x, **y)
            return f
        monkeypatch.setattr(os, "replace", flaky(real_replace))
        monkeypatch.setattr(os, "rename", flaky(real_rename))
        try:
            build(tmp_path, fs2, blobs2, FakeDrive(meta2))
            succeeded = calls["n"] < k
        except OSError:
            pass
        monkeypatch.setattr(os, "replace", real_replace)
        monkeypatch.setattr(os, "rename", real_rename)
        entries = manifest_is_consistent(tmp_path)
        if not succeeded:
            assert (tmp_path / "g4.json").read_bytes() == old
        assert len({e["modifiedTime"] for e in entries}) == 1
    assert succeeded and k >= 2


@pytest.mark.parametrize("stage", ["after_first_fetch", "before_pointer", "pointer_replace"])
def test_injected_failures_never_mix_generations(tmp_path, monkeypatch, stage):
    fs, blobs, meta = listing("v1")
    build(tmp_path, fs, blobs, FakeDrive(meta))
    old = (tmp_path / "g4.json").read_bytes()
    fs2, blobs2, meta2 = listing("v2")
    hook = None
    if stage == "after_first_fetch":
        seen = []
        def hook(f):  # noqa: E306
            seen.append(f["id"])
            if len(seen) == 2:
                raise OSError("network")
    elif stage == "before_pointer":
        monkeypatch.setattr(km, "atomic_write_json", lambda *a, **k: (_ for _ in ()).throw(OSError("crash")))
    else:
        real = os.replace
        monkeypatch.setattr(os, "replace", lambda a, b, *x, **y: (_ for _ in ()).throw(OSError("crash")) if str(b).endswith("g4.json") else real(a, b, *x, **y))
    with pytest.raises(OSError):
        build(tmp_path, fs2, blobs2, FakeDrive(meta2), hook=hook)
    monkeypatch.undo()
    assert (tmp_path / "g4.json").read_bytes() == old
    manifest_is_consistent(tmp_path)


def test_concurrent_builds_leave_one_complete_manifest(tmp_path):
    fs, blobs, meta = listing("v1")
    fs2, blobs2, meta2 = listing("v2")
    errs = []

    def go(a, b, c):
        try:
            build(tmp_path, a, b, FakeDrive(c))
        except Exception as e:  # pragma: no cover
            errs.append(e)
    t1 = threading.Thread(target=go, args=(fs, blobs, meta))
    t2 = threading.Thread(target=go, args=(fs2, blobs2, meta2))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert not errs
    entries = manifest_is_consistent(tmp_path)
    assert len({e["modifiedTime"] for e in entries}) == 1        # not mixed


def test_cache_with_wrong_bytes_is_not_reused(tmp_path):
    fs, blobs, meta = listing("v1")
    entries = build(tmp_path, fs, blobs, FakeDrive(meta))
    loc = Path(km.load_manifest(tmp_path / "g4.json")[0]["local_abs"])
    os.chmod(loc, 0o600)
    loc.write_bytes(b"tampered cache")
    report = []                              # fetch runs in dl's download worker: fetched ids come from report
    build(tmp_path, fs, blobs, FakeDrive(meta), report=report)
    calls = [i for i, src in report if src == "fetch"]
    assert entries[0]["id"] in calls
    manifest_is_consistent(tmp_path)


def test_drive_md5_mismatch_is_refused(tmp_path):
    fs, blobs, meta = listing("v1")
    meta["d004"]["md5Checksum"] = "0" * 32
    with pytest.raises(Exception, match="md5"):
        build(tmp_path, fs, blobs, FakeDrive(meta))


@pytest.mark.parametrize("bad_id", ["../evil", "a/b", "..", "x\\y", ""])
def test_drive_id_is_sanitised(tmp_path, bad_id):
    fs, blobs, meta = listing("v1")
    old = fs[0]["id"]
    fs[0]["id"] = bad_id
    blobs[bad_id] = blobs[old]
    meta[bad_id] = meta[old]
    with pytest.raises(Exception, match="id"):
        build(tmp_path, fs, blobs, FakeDrive(meta))


def test_download_cap_is_enforced_before_writing():
    w = dl.CappedWriter(10)
    w.write(b"12345")
    import kd_zip
    with pytest.raises(kd_zip.DocxError):
        w.write(b"678901")
    assert w.getvalue() == b"12345"


# ---------------- G4: strict slot / HK ----------------

@pytest.mark.parametrize("name", [
    "G4 U1 L10_Polish.docx", "G4 REVIEW 10_Polish.docx", "G4 U010 L1_Polish.docx", "G4 U0 L1_Polish.docx",
    "G4 U21 L1_Polish.docx", "G4 U1 L4_Polish.docx", "G4 U1 L1 U2_Polish.docx", "G4 U1 L1 L2_Polish.docx",
    "G4 Review 1 U1 L1_Polish.docx", "G4_Polish.docx", "G4 REVIEW 5_Polish.docx",
])
def test_bad_slot_names_are_rejected(name):
    with pytest.raises(km.ManifestError):
        km.slot_from_name(name)


@pytest.mark.parametrize("name,slot", [("G4 U7 L3 V1_Polish.docx", "U7 L3"), ("G4 U20 L2_Polish.docx", "U20 L2"),
                                       ("G4 REVIEW 4_Polish.docx", "R4"), ("G4_U1_L1_Polish.docx", "U1 L1")])
def test_good_slot_names(name, slot):
    assert km.slot_from_name(name) == slot


def test_hk_must_match_slot_mapping(tmp_path):
    man, entries = make_corpus(tmp_path)
    entries[0]["path"] = entries[0]["path"].replace("HK 1", "HK 2")        # U1 L1 under HK 2
    with pytest.raises(km.ManifestError, match="HK"):
        km.validate(entries, str(tmp_path))


def test_hk_rules_are_versioned():
    assert km.HK_RULES_VERSION and km.expected_hk("U10 L3") == "HK1" and km.expected_hk("U11 L1") == "HK2"
    assert km.expected_hk("R2") == "HK1" and km.expected_hk("R3") == "HK2"


# ---------------- G5: repo hygiene + resource bounds ----------------

def test_gitignore_covers_outputs_and_private_data():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    for pat in ("/runs/", "g4/", "g4.json", "g4_res.json", "files.json", "service_account.json", "*.xlsx", "*.docx"):
        assert pat in ignored, pat


def test_no_private_data_or_outputs_tracked():
    p = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True)
    if p.returncode != 0:
        pytest.skip("not a git checkout")
    bad = [f for f in p.stdout.splitlines()
           if f.startswith(("runs/", "g4/")) or f in ("g4.json", "g4_res.json", "files.json")
           or "service_account" in f or f.endswith((".docx", ".xlsx"))]
    assert bad == []


try:
    import kd_runner  # noqa: E402
except ImportError:      # absent at baseline 7a9074d2: these tests must fail there, not abort collection
    kd_runner = None


def test_analysis_timeout_fails_closed():
    with pytest.raises(kd_runner.RunnerError, match="timeout|thời gian"):
        kd_runner.analyze_isolated(b"x", timeout=0.5, memory=None, _cmd=[sys.executable, "-c", "import time; time.sleep(5)"])


@pytest.mark.skipif(sys.platform == "win32", reason="RLIMIT_AS is POSIX only (documented)")
def test_analysis_memory_cap_fails_closed():
    with pytest.raises(kd_runner.RunnerError):
        kd_runner.analyze_isolated(b"x", timeout=30, memory=256 * 1024 * 1024,
                                   _cmd=[sys.executable, "-c", "b = bytearray(1024 * 1024 * 1024); print(len(b))"])


def test_analysis_error_fails_closed():
    with pytest.raises(kd_runner.RunnerError):
        kd_runner.analyze_isolated(b"not a docx", timeout=30, memory=None)


def test_isolated_analysis_matches_in_process():
    data = docx_bytes(T(q("1"), q("2", body="dog")))
    assert kd_runner.analyze_isolated(data, timeout=60, memory=None) == json.loads(json.dumps(kd.analyze(data)))


@pytest.mark.parametrize("var,value", [("KD_ANALYZE_TIMEOUT", "0"), ("KD_ANALYZE_TIMEOUT", "-3"), ("KD_ANALYZE_TIMEOUT", "x"),
                                       ("KD_ANALYZE_MAX_MEMORY", "0"), ("KD_DOWNLOAD_TIMEOUT", "-1")])
def test_resource_config_must_be_positive(monkeypatch, var, value):
    monkeypatch.setenv(var, value)
    with pytest.raises(kd_runner.RunnerError):
        kd_runner.resource_limits()


def test_central_directory_bounded_before_zipfile(monkeypatch):
    import kd_zip
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", b"<a/>")
    data = bytearray(buf.getvalue())
    e = data.rfind(b"PK\x05\x06")
    data[e + 8:e + 10] = (5000).to_bytes(2, "little")
    data[e + 10:e + 12] = (5000).to_bytes(2, "little")
    monkeypatch.setattr(kd_zip.zipfile, "ZipFile", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ZipFile reached")))
    with pytest.raises(kd_zip.DocxError, match="entries|mục"):
        kd_zip.read_docx(bytes(data))
