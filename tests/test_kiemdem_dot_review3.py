"""Dot review round 3 on fix/kiemdem-audit-20261229 @ 34afbf33.

S1 run snapshot = independent owner-only copy (no hardlink to the source),
S2 generation marker digest + verification on load + private modes,
S3 hard wall-clock deadline for each download transaction and finite resource limits.
"""
import glob
import hashlib
import json
import multiprocessing
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path[:0] = [str(ROOT), str(TESTS)]
from kiemdem_fixtures import HEAD, SLOTS, docx_bytes, heading, make_corpus, make_run, need, q, slot_hk, slot_name, tbl  # noqa: E402

need("lxml")
need("openpyxl")
import dl  # noqa: E402
import kd_manifest as km  # noqa: E402
import kd_runner  # noqa: E402

POSIX = os.name == "posix"


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def run_py(cwd, *args, umask=None):
    pre = (lambda: os.umask(umask)) if umask is not None and POSIX else None
    return subprocess.run([sys.executable, str(ROOT / "run.py"), *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", preexec_fn=pre)


def xl_py(*args, umask=None):
    pre = (lambda: os.umask(umask)) if umask is not None and POSIX else None
    return subprocess.run([sys.executable, str(ROOT / "xl.py"), *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8", preexec_fn=pre)


# ---------------- S1: pinned run input is an independent copy ----------------

def test_pinned_inputs_do_not_share_inode_and_survive_source_overwrite(tmp_path):
    run_dir = make_run(tmp_path)
    entries = km.load_manifest(tmp_path / "g4.json")
    src = Path(entries[0]["local_abs"])
    pinned = run_dir / "inputs" / (entries[0]["sha256"] + ".docx")
    assert os.stat(src).st_ino != os.stat(pinned).st_ino
    before = pinned.read_bytes()
    os.chmod(src, 0o600)
    with open(src, "r+b") as fh:                       # same length, same inode, different bytes
        data = bytearray(fh.read()); data[-30] ^= 0xFF; fh.seek(0); fh.write(bytes(data))
    assert pinned.read_bytes() == before
    assert hashlib.sha256(before).hexdigest() == entries[0]["sha256"]
    p = xl_py(run_dir, tmp_path / "o.xlsx")
    assert p.returncode == 0, p.stderr


def test_pin_input_writes_the_verified_bytes_not_the_live_source(tmp_path):
    import run
    man, entries = make_corpus(tmp_path)
    e = km.load_manifest(man)[0]
    data = km.snapshot(e)
    os.chmod(e["local_abs"], 0o600)
    Path(e["local_abs"]).write_bytes(b"x" * len(data))        # source changes after the verified read
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    run.pin_input(e, data, str(inputs))
    dst = inputs / (e["sha256"] + ".docx")
    assert dst.read_bytes() == data
    assert os.stat(dst).st_ino != os.stat(e["local_abs"]).st_ino
    if POSIX:
        assert mode(dst) == 0o600


# ---------------- S2: generation contract ----------------

class FakeDrive:
    """slow: {("get", fileId, n): seconds} delays the n-th metadata call for that file (1 = before, 2 = after)."""
    def __init__(self, meta, slow=None):
        self.meta, self.slow, self.n = meta, slow or {}, {}

    def files(self):
        return self

    def get(self, fileId, **kw):
        self.n[fileId] = self.n.get(fileId, 0) + 1
        m = dict(self.meta[fileId])
        delay = self.slow.get(("get", fileId, self.n[fileId]))
        slow = self.slow

        class Req:
            def execute(self_):
                d = delay if delay is not None else slow.get(("get", fileId, "*"))
                if d:
                    time.sleep(d)
                return m
        return Req()


def listing(tag="v1"):
    fs, blobs, meta = [], {}, {}
    for i, s in enumerate(SLOTS):
        fid = f"d{i:03d}"
        fs.append(dict(id=fid, name=slot_name(s), path=f"/1. TIỂU HỌC/LỚP 4/{slot_hk(s)}/{slot_name(s)}",
                       mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                       modifiedTime="2026-09-10T00:00:01Z" if tag == "v1" else "2026-09-10T00:00:02Z"))
        blobs[fid] = docx_bytes(heading("Test") + tbl(HEAD, q("1", body=f"cat {i} {tag}")))
        fs[-1]["version"] = "100" if tag == "v1" else "101"                                  # truthful Drive version
        meta[fid] = {"id": fid, "mimeType": fs[-1]["mimeType"], "version": fs[-1]["version"], "modifiedTime": fs[-1]["modifiedTime"],   # truthful fake
                     "md5Checksum": hashlib.md5(blobs[fid]).hexdigest(), "size": str(len(blobs[fid]))}
    return fs, blobs, meta


def build(tmp_path, tag="v1", drive=None, fetch=None, **kw):
    fs, blobs, meta = listing(tag)
    drive = drive or FakeDrive(meta)
    fetch = fetch or (lambda d, f, cap: blobs[f["id"]])
    return dl.build(drive, fs, out_dir=str(tmp_path / "g4"), manifest=str(tmp_path / "g4.json"), fetch=fetch, **kw)


def marker_of(tmp_path):
    entries = json.loads((tmp_path / "g4.json").read_text(encoding="utf-8"))
    gen = entries[0]["generation"]
    return entries, json.loads((tmp_path / "g4" / "generations" / gen / "GENERATION.json").read_text(encoding="utf-8"))


def test_generation_marker_digest_equals_final_manifest(tmp_path):
    build(tmp_path)
    entries, marker = marker_of(tmp_path)
    assert marker["generation"] == entries[0]["generation"]
    assert marker["manifest_digest"] == km.canonical_digest(entries)
    km.load_manifest(tmp_path / "g4.json")             # verified load succeeds


def _tamper_manifest(tmp_path, fn):
    entries = json.loads((tmp_path / "g4.json").read_text(encoding="utf-8"))
    fn(entries, tmp_path)
    (tmp_path / "g4.json").write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")


def _rebind(entries, tmp_path):
    for e in entries: e["generation"] = "20990101T000000Z-forged"


def _escape(entries, tmp_path):
    src = Path(tmp_path / entries[0]["local"]).resolve()
    outside = tmp_path / "outside.docx"
    outside.write_bytes(src.read_bytes())
    entries[0]["local"] = "outside.docx"


def _symlink(entries, tmp_path):
    src = (tmp_path / entries[0]["local"]).resolve()
    outside = tmp_path / "outside.docx"
    outside.write_bytes(src.read_bytes())
    gen_dir = src.parent
    os.chmod(gen_dir, 0o700)
    link = gen_dir / "link.docx"
    os.symlink(outside, link)
    entries[0]["local"] = os.path.relpath(link, tmp_path)


def _mixed(entries, tmp_path):
    """10 entries taken whole (sha/size/local/generation) from the OTHER complete generation: only the mix is wrong."""
    gens = tmp_path / "g4" / "generations"
    other = [g.name for g in gens.iterdir() if not g.name.startswith(".") and g.name != entries[0]["generation"]][0]
    om = {m["id"]: m for m in json.loads((gens / other / "GENERATION.json").read_text(encoding="utf-8"))["entries"]}
    for e in entries[:10]:
        e.update(generation=other, sha256=om[e["id"]]["sha256"], size=om[e["id"]]["size"],
                 local=str(Path(e["local"]).parent.parent / other / Path(e["local"]).name))


@pytest.mark.parametrize("tamper", ["marker_missing", "marker_digest", "rebind", "escape", "symlink", "mixed", "legacy"])
def test_bad_generation_is_refused_before_analysis(tmp_path, tamper):
    build(tmp_path)
    if tamper == "mixed":
        build(tmp_path, tag="v2")
    entries, marker = marker_of(tmp_path)
    gdir = tmp_path / "g4" / "generations" / entries[0]["generation"]
    if tamper == "marker_missing":
        os.chmod(gdir, 0o700); os.chmod(gdir / "GENERATION.json", 0o600)
        (gdir / "GENERATION.json").unlink()
    elif tamper == "marker_digest":
        os.chmod(gdir, 0o700); os.chmod(gdir / "GENERATION.json", 0o600)
        marker["manifest_digest"] = "0" * 64
        (gdir / "GENERATION.json").write_text(json.dumps(marker), encoding="utf-8")
    elif tamper == "rebind":
        _tamper_manifest(tmp_path, _rebind)
    elif tamper == "escape":
        _tamper_manifest(tmp_path, _escape)
    elif tamper == "symlink":
        _tamper_manifest(tmp_path, _symlink)
    elif tamper == "mixed":
        _tamper_manifest(tmp_path, _mixed)
    elif tamper == "legacy":
        _tamper_manifest(tmp_path, lambda es, t: [e.pop("generation") for e in es])
    with pytest.raises(km.ManifestError, match="generation|GENERATION|legacy"):
        km.load_manifest(tmp_path / "g4.json")
    p = run_py(tmp_path)
    assert p.returncode != 0
    assert not glob.glob(str(tmp_path / "runs" / "*" / "inputs" / "*.docx"))   # refused before any analysis


@pytest.mark.skipif(not POSIX, reason="POSIX permission bits; on Windows only the owner ACL of the profile applies (documented)")
@pytest.mark.parametrize("umask", [0o002, 0o022])
def test_private_modes_under_common_umasks(tmp_path, umask):
    seen = tmp_path / "staging_modes.txt"            # fetch runs in the download worker process: record via a file

    blobs = listing()[1]

    def fetch(d, f, cap):
        with open(seen, "a") as fh:
            for st in glob.glob(str(tmp_path / "g4" / "generations" / ".tmp-*")):
                fh.write(f"{mode(st)}\n")
        return blobs[f["id"]]
    old = os.umask(umask)
    try:
        entries = build(tmp_path, fetch=fetch)
    finally:
        os.umask(old)
    gens = tmp_path / "g4" / "generations"
    gdir = gens / entries[0]["generation"]
    assert mode(gens) == 0o700 and mode(gdir) & 0o077 == 0
    staging_modes = [int(x) for x in seen.read_text().split()]
    assert all(m == 0o700 for m in staging_modes) and staging_modes
    assert {mode(p) & 0o077 for p in gdir.iterdir()} == {0}
    assert mode(tmp_path / "g4.json") & 0o077 == 0
    assert run_py(tmp_path, umask=umask).returncode == 0
    (run_dir,) = (tmp_path / "runs").iterdir()
    assert mode(tmp_path / "runs") & 0o077 == 0 and mode(run_dir) == 0o700 and mode(run_dir / "inputs") == 0o700
    for p in list(run_dir.iterdir()) + list((run_dir / "inputs").iterdir()):
        if p.is_file():
            assert mode(p) & 0o077 == 0, p
    assert xl_py(run_dir, run_dir / "o.xlsx", umask=umask).returncode == 0
    assert mode(run_dir / "o.xlsx") & 0o077 == 0


# ---------------- S3: hard deadline for each download transaction ----------------

@pytest.mark.parametrize("value", ["inf", "-inf", "nan", "1e309", "0", "-1"])
@pytest.mark.parametrize("var", ["KD_ANALYZE_TIMEOUT", "KD_DOWNLOAD_TIMEOUT"])
def test_timeouts_must_be_finite_positive(monkeypatch, var, value):
    monkeypatch.setenv(var, value)
    with pytest.raises(kd_runner.RunnerError):
        kd_runner.resource_limits()


def _hang_case(case, blobs):
    if case == "execute_hangs":
        return {("get", "d003", "*"): 6}, None
    if case == "after_metadata_hangs":
        return {("get", "d003", 2): 6}, None
    if case == "fetch_hangs":
        return None, lambda d, f, cap: (time.sleep(6) if f["id"] == "d003" else None) or blobs[f["id"]]
    if case == "last_chunk_late":
        return None, lambda d, f, cap: (time.sleep(2.5) if f["id"] == "d003" else None) or blobs[f["id"]]


@pytest.mark.parametrize("case", ["execute_hangs", "after_metadata_hangs", "fetch_hangs", "last_chunk_late"])
def test_download_transaction_deadline_fails_closed(tmp_path, monkeypatch, case):
    build(tmp_path)                                     # an existing good generation + pointer
    old = (tmp_path / "g4.json").read_bytes()
    old_gens = sorted(os.listdir(tmp_path / "g4" / "generations"))
    fs, blobs, meta = listing("v2")
    slow, fetch = _hang_case(case, blobs)
    monkeypatch.setenv("KD_DOWNLOAD_TIMEOUT", "1")
    t0 = time.monotonic()
    with pytest.raises((kd_runner.RunnerError, TimeoutError)):
        dl.build(FakeDrive(meta, slow), fs, out_dir=str(tmp_path / "g4"), manifest=str(tmp_path / "g4.json"),
                 fetch=fetch or (lambda d, f, cap: blobs[f["id"]]))
    assert time.monotonic() - t0 < 5.0                 # enforced near the deadline, not after the hang ends
    assert multiprocessing.active_children() == []     # worker killed and reaped
    assert (tmp_path / "g4.json").read_bytes() == old
    assert sorted(os.listdir(tmp_path / "g4" / "generations")) == old_gens
    km.load_manifest(tmp_path / "g4.json")


def test_download_within_deadline_still_succeeds(tmp_path, monkeypatch):
    monkeypatch.setenv("KD_DOWNLOAD_TIMEOUT", "30")
    entries = build(tmp_path)
    assert len(entries) == 64 and multiprocessing.active_children() == []
