"""Dot review round 5 on fix/kiemdem-audit-20261229 @ 02eca965.

F1 freshness: Drive files.version (int64, bumps on every server-side change) is bound from the listing through
   dl.version before/after, the cache, the manifest and a v2 generation marker; v1 generations never hit the cache
   and cannot be used for the official path.
F2 reads never block on a FIFO/device (O_NONBLOCK + fstat on the FD before reading) and the manifest pointer /
   listing are private files (owner, 0600, nlink 1, bounded, no duplicate JSON keys).
F3 the generation path is anchored at the manifest directory and walked with openat(O_NOFOLLOW): an alias/symlink
   anywhere from the operator root (g4) down to the file is refused.
"""
import hashlib
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path[:0] = [str(ROOT), str(TESTS)]
from kiemdem_fixtures import HEAD, SLOTS, docx_bytes, heading, need, q, slot_hk, slot_name, tbl  # noqa: E402

need("lxml")
need("openpyxl")
import dl  # noqa: E402
import kd_manifest as km  # noqa: E402

POSIX = os.name == "posix"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
GDOC = "application/vnd.google-apps.document"
posix_only = pytest.mark.skipif(not POSIX, reason="FIFO / POSIX owner+mode bits; Windows ACL is UNKNOWN (documented HOLD)")
HANG = 20       # seconds: a child that blocks this long is a hang (the fixed code answers in well under a second)


def run_py(cwd, *args):
    return subprocess.run([sys.executable, str(ROOT / "run.py"), *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", timeout=600)


def xl_py(*args):
    return subprocess.run([sys.executable, str(ROOT / "xl.py"), *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8", timeout=600)


class FakeDrive:
    def __init__(self, meta, per_call=None):
        self.meta, self.per_call, self.n = meta, per_call, {}

    def files(self):
        return self

    def get(self, fileId, **kw):
        self.n[fileId] = self.n.get(fileId, 0) + 1
        m = dict(self.meta[fileId])
        if self.per_call:
            m = self.per_call(fileId, self.n[fileId], m)

        class Req:
            def execute(self_):
                return m
        return Req()


def listing(version="100", mime=DOCX, content="v1", mtime="2026-09-10T00:00:01Z"):
    fs, blobs, meta = [], {}, {}
    for i, s in enumerate(SLOTS):
        fid = f"d{i:03d}"
        fs.append(dict(id=fid, name=slot_name(s), path=f"/1. TIỂU HỌC/LỚP 4/{slot_hk(s)}/{slot_name(s)}", mimeType=mime,
                       modifiedTime=mtime, version=version))
        blobs[fid] = docx_bytes(heading("Test") + tbl(HEAD, q("1", body=f"cat {i} {content}")))
        meta[fid] = {"id": fid, "mimeType": mime, "version": version, "modifiedTime": mtime}
        if mime == DOCX:
            meta[fid].update(md5Checksum=hashlib.md5(blobs[fid]).hexdigest(), size=str(len(blobs[fid])))
    return fs, blobs, meta


def build(tmp_path, fs, blobs, meta, per_call=None, report=None, out="g4"):
    return dl.build(FakeDrive(meta, per_call), fs, out_dir=str(tmp_path / out), manifest=str(tmp_path / "g4.json"),
                    fetch=lambda d, f, cap: blobs[f["id"]], report=report)


def pointer(tmp_path):
    return (tmp_path / "g4.json").read_bytes()


def gens(tmp_path):
    return sorted(os.listdir(tmp_path / "g4" / "generations"))


def gen_dir(tmp_path):
    e = json.loads(pointer(tmp_path))
    return tmp_path / "g4" / "generations" / e[0]["generation"]


# ---------------- F1: Drive version freshness ----------------

def test_gdoc_new_version_same_modified_time_is_refetched(tmp_path):
    """Dot repro: 64 GDOC exported at version 100, then Drive version 101 with the SAME id + modifiedTime and no
    md5/size, different export content. The second build must fetch all 64 and publish the new bytes."""
    fs, blobs, meta = listing("100", GDOC, "old")
    build(tmp_path, fs, blobs, meta)
    fs2, blobs2, meta2 = listing("101", GDOC, "new")
    rep = []
    entries = build(tmp_path, fs2, blobs2, meta2, report=rep)
    assert [src for _, src in rep].count("fetch") == 64 and not [s for _, s in rep if s == "cache"]
    assert {e["id"]: e["sha256"] for e in entries} == {k: hashlib.sha256(v).hexdigest() for k, v in blobs2.items()}
    assert {e["version"] for e in entries} == {"101"}
    km.load_manifest(tmp_path / "g4.json")


def test_same_version_still_uses_cache(tmp_path):
    fs, blobs, meta = listing("100", GDOC)
    build(tmp_path, fs, blobs, meta)
    rep = []
    build(tmp_path, fs, blobs, meta, report=rep)
    assert {s for _, s in rep} == {"cache"}


@pytest.mark.parametrize("mime", [DOCX, GDOC])
def test_version_drift_between_before_and_after_is_refused(tmp_path, mime):
    fs, blobs, meta = listing("100", mime)
    build(tmp_path, fs, blobs, meta)
    old, old_g = pointer(tmp_path), gens(tmp_path)
    fs2, blobs2, meta2 = listing("101", mime, "new")

    def per_call(f, n, m):
        if f == "d007" and n == 2:
            m["version"] = "102"                 # time/md5/size unchanged, only version moves
        return m
    with pytest.raises(km.ManifestError, match="đổi|version"):
        build(tmp_path, fs2, blobs2, meta2, per_call=per_call)
    assert pointer(tmp_path) == old and gens(tmp_path) == old_g


@pytest.mark.parametrize("bad", [None, "", "abc", "0", "-1", "1.5", "1e3", True, -1, 0, "99999999999999999999"])
@pytest.mark.parametrize("where", ["listing", "drive"])
def test_missing_or_malformed_version_fails_closed(tmp_path, where, bad):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    old, old_g = pointer(tmp_path), gens(tmp_path)
    fs2, blobs2, meta2 = listing("101", content="new")
    target = fs2[3] if where == "listing" else meta2["d003"]
    if bad is None:
        target.pop("version")
    else:
        target["version"] = bad
    with pytest.raises(km.ManifestError, match="version"):
        build(tmp_path, fs2, blobs2, meta2)
    assert pointer(tmp_path) == old and gens(tmp_path) == old_g


def test_stale_listing_version_is_refused(tmp_path):
    fs, blobs, meta = listing("100")
    meta["d010"]["version"] = "105"              # Drive moved on since the listing: run gd.py again
    with pytest.raises(km.ManifestError, match="version"):
        build(tmp_path, fs, blobs, meta)
    assert not (tmp_path / "g4.json").exists()


def test_binary_md5_and_size_are_still_bound(tmp_path):
    fs, blobs, meta = listing("100")
    meta["d001"]["md5Checksum"] = "0" * 32
    with pytest.raises(km.ManifestError, match="md5"):
        build(tmp_path, fs, blobs, meta)
    fs, blobs, meta = listing("100")
    meta["d001"]["size"] = "11"
    with pytest.raises(km.ManifestError, match="size"):
        build(tmp_path, fs, blobs, meta)


def test_version_is_digested_and_in_marker_v2(tmp_path):
    fs, blobs, meta = listing("100")
    entries = build(tmp_path, fs, blobs, meta)
    marker = json.loads((gen_dir(tmp_path) / "GENERATION.json").read_text(encoding="utf-8"))
    assert marker["schema"] == km.GEN_SCHEMA and marker["privacy_at_creation"] == km.PRIVACY
    assert all(m["version"] == "100" for m in marker["entries"])
    changed = [dict(e) for e in entries]
    changed[0]["version"] = "999"
    assert km.canonical_digest(changed) != km.canonical_digest(entries)
    legacy = [{k: v for k, v in e.items() if k != "version"} for e in entries]     # v1 digest unchanged by the new field
    assert km.canonical_digest(legacy) == hashlib.sha256(json.dumps(sorted(
        ({k: e.get(k) for k in km.DIGEST_FIELDS} for e in legacy), key=lambda r: r["slot"]),
        ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _downgrade_to_v1(tmp_path):
    """Rewrite the current generation as a round-4 style v1 generation (no version), all hashes consistent."""
    entries = json.loads(pointer(tmp_path))
    for e in entries:
        e.pop("version")
    g = gen_dir(tmp_path)
    os.chmod(g / "GENERATION.json", 0o600)
    marker = {"schema": km.GEN_SCHEMA_V1, "generation": entries[0]["generation"], "manifest_digest": km.canonical_digest(entries),
              "entries": [{"id": e["id"], "slot": e["slot"], "sha256": e["sha256"], "size": e["size"], "file": e["id"] + ".docx"}
                          for e in entries]}
    (g / "GENERATION.json").write_text(json.dumps(marker), encoding="utf-8")
    os.chmod(g / "GENERATION.json", 0o400)
    km.atomic_write_json(str(tmp_path / "g4.json"), entries)


def test_v1_generation_is_staging_only_and_never_a_cache_hit(tmp_path):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    _downgrade_to_v1(tmp_path)
    _, prov, _ = km.load_manifest(tmp_path / "g4.json", with_provenance=True)
    assert prov["schema"] == "generation-v1"
    p = run_py(tmp_path, "--require-generation")
    assert p.returncode != 0 and "version" in p.stderr
    rep = []
    build(tmp_path, fs, blobs, meta, report=rep)                   # same listing: v1 entries must not be reused
    assert {s for _, s in rep} == {"fetch"}


def test_v1_run_cannot_be_pinned_and_is_labelled(tmp_path):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    _downgrade_to_v1(tmp_path)
    assert run_py(tmp_path).returncode == 0
    (run_dir,) = (tmp_path / "runs").iterdir()
    raw = (gen_dir(tmp_path) / "GENERATION.json").read_bytes()
    dig = km.canonical_digest(json.loads(pointer(tmp_path)))
    p = xl_py(run_dir, tmp_path / "pin.xlsx", "--expect-marker-sha256", hashlib.sha256(raw).hexdigest(), "--expect-manifest-digest", dig)
    assert p.returncode != 0 and "v1" in p.stderr and not (tmp_path / "pin.xlsx").exists()
    assert xl_py(run_dir, tmp_path / "o.xlsx").returncode == 0
    import openpyxl
    rows = {r[0].value: r[1].value for r in openpyxl.load_workbook(tmp_path / "o.xlsx")["Run"].iter_rows()}
    assert rows["drive_version_bound"].startswith("KHÔNG") and rows["source_lineage"].startswith("STAGING")


# ---------------- F2: non-regular files and pointer privacy ----------------

def _probe(code, timeout=HANG):
    """Run code in a child so a regression (blocking open) cannot hang the test process."""
    return subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True, encoding="utf-8",
                          timeout=timeout, env=dict(os.environ, PYTHONPATH=str(ROOT)))


@posix_only
def test_read_private_on_fifo_does_not_block(tmp_path):
    fifo = tmp_path / "f"
    os.mkfifo(fifo, 0o600)
    p = _probe(f"""
        import kd_manifest as km
        try:
            km.read_private({str(fifo)!r}, 'fifo', 1024)
        except km.ManifestError as x:
            print('REFUSED', x)
    """)
    assert "REFUSED" in p.stdout and "FIFO" in p.stdout


@posix_only
@pytest.mark.parametrize("what", ["pointer", "marker"])
def test_fifo_in_manifest_or_generation_is_refused_without_blocking(tmp_path, what):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    target = tmp_path / "g4.json" if what == "pointer" else gen_dir(tmp_path) / "GENERATION.json"
    if what == "marker":
        os.chmod(target, 0o600)
    target.unlink()
    os.mkfifo(target, 0o600)
    p = _probe(f"""
        import kd_manifest as km
        try:
            km.load_manifest({str(tmp_path / 'g4.json')!r})
        except km.ManifestError as x:
            print('REFUSED', x)
    """)
    assert "REFUSED" in p.stdout
    assert run_py(tmp_path).returncode != 0


def _gen_run(tmp_path):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    assert run_py(tmp_path).returncode == 0
    (run_dir,) = (tmp_path / "runs").iterdir()
    return run_dir


@posix_only
@pytest.mark.parametrize("name", ["result.json", "COMPLETE.json", "manifest.json", "GENERATION.json"])
def test_fifo_in_run_is_refused_without_blocking_and_keeps_workbook(tmp_path, name):
    run_dir = _gen_run(tmp_path)
    out = tmp_path / "o.xlsx"
    assert xl_py(run_dir, out).returncode == 0
    before = out.read_bytes()
    os.chmod(run_dir / name, 0o600)
    (run_dir / name).unlink()
    os.mkfifo(run_dir / name, 0o600)
    p = subprocess.run([sys.executable, str(ROOT / "xl.py"), str(run_dir), str(out)], capture_output=True, text=True,
                       encoding="utf-8", timeout=HANG)
    assert p.returncode != 0 and out.read_bytes() == before


@posix_only
@pytest.mark.parametrize("defect", ["mode_0644", "hardlink", "symlink", "duplicate_key", "oversize"])
def test_manifest_pointer_must_be_private_bounded_strict_json(tmp_path, defect, monkeypatch):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    man = tmp_path / "g4.json"
    if defect == "mode_0644":
        os.chmod(man, 0o644)
    elif defect == "hardlink":
        os.link(man, tmp_path / "alias.json")
    elif defect == "symlink":
        os.rename(man, tmp_path / "real.json")
        os.symlink(tmp_path / "real.json", man)
    elif defect == "duplicate_key":
        raw = man.read_text(encoding="utf-8")
        man.write_text(raw.replace('"slot":', '"slot": "R1", "slot":', 1), encoding="utf-8")
    elif defect == "oversize":
        monkeypatch.setattr(km, "MANIFEST_MAX", 100)
    with pytest.raises(km.ManifestError, match="mode|hardlink|mở được|trùng|giới hạn"):
        km.load_manifest(man)
    if defect != "oversize":
        assert run_py(tmp_path).returncode != 0
        assert not list((tmp_path / "runs").glob("*/inputs/*.docx"))


@posix_only
def test_manifest_pointer_owned_by_other_uid_is_refused(tmp_path, monkeypatch):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    real = os.getuid()
    monkeypatch.setattr(km.os, "getuid", lambda: real + 1)
    with pytest.raises(km.ManifestError, match=r"manifest g4\.json: thuộc UID"):   # the pointer itself, before the generation
        km.load_manifest(tmp_path / "g4.json")


@posix_only
def test_public_listing_file_is_refused_by_dl_main(tmp_path, capsys):
    fs, _, _ = listing("100")
    lst = tmp_path / "files.json"
    lst.write_text(json.dumps(fs), encoding="utf-8")
    os.chmod(lst, 0o644)
    assert dl.main(["--files", str(lst), "--out-dir", str(tmp_path / "g4"), "--manifest", str(tmp_path / "g4.json")]) == 2
    err = capsys.readouterr().err
    assert "listing" in err and "mode" in err
    assert not (tmp_path / "g4.json").exists()


def test_gd_writes_listing_atomically_owner_only():
    src = (ROOT / "gd.py").read_text(encoding="utf-8")
    assert "km.atomic_write_json('files.json'" in src and "open('files.json','w'" not in src
    assert "version" in src.split("fields=")[1].split(")")[0]


# ---------------- F3: anchored canonical path ----------------

@posix_only
@pytest.mark.parametrize("alias", ["g4_root_symlink", "docx_symlink"])
def test_symlink_from_operator_root_to_file_is_refused(tmp_path, alias):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    if alias == "g4_root_symlink":                     # Dot probe: rename g4 -> actual, symlink g4 -> actual
        os.rename(tmp_path / "g4", tmp_path / "actual")
        os.symlink(tmp_path / "actual", tmp_path / "g4")
    else:
        g = gen_dir(tmp_path)
        f = next(g.glob("*.docx"))
        os.chmod(g, 0o700)
        os.rename(f, tmp_path / "moved.docx")
        os.symlink(tmp_path / "moved.docx", f)
    with pytest.raises(km.ManifestError, match="symlink|mở được|sai loại"):
        km.load_manifest(tmp_path / "g4.json")
    p = run_py(tmp_path)
    assert p.returncode != 0 and not list((tmp_path / "runs").glob("*/inputs/*.docx"))


def test_normal_private_paths_are_accepted(tmp_path):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    entries, prov, _ = km.load_manifest(tmp_path / "g4.json", with_provenance=True)
    assert prov["schema"] == "generation" and len(entries) == 64
    assert run_py(tmp_path, "--require-generation").returncode == 0


def test_out_dir_outside_manifest_dir_is_refused(tmp_path):
    fs, blobs, meta = listing("100")
    (tmp_path / "m").mkdir()
    with pytest.raises(km.ManifestError, match="out_dir"):
        dl.build(FakeDrive(meta), fs, out_dir=str(tmp_path / "g4"), manifest=str(tmp_path / "m" / "g4.json"),
                 fetch=lambda d, f, cap: blobs[f["id"]])


@pytest.mark.parametrize("local", ["../g4/generations/{g}/{i}.docx", "./g4/generations/{g}/{i}.docx", "g4//generations/{g}/{i}.docx",
                                   "{abs}/g4/generations/{g}/{i}.docx"])
def test_non_canonical_local_is_refused(tmp_path, local):
    fs, blobs, meta = listing("100")
    build(tmp_path, fs, blobs, meta)
    entries = json.loads(pointer(tmp_path))
    entries[0]["local"] = local.format(g=entries[0]["generation"], i=entries[0]["id"], abs=str(tmp_path)).replace("/", os.sep)
    km.atomic_write_json(str(tmp_path / "g4.json"), entries)
    with pytest.raises(km.ManifestError):
        km.load_manifest(tmp_path / "g4.json")
