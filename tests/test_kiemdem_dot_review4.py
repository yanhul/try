"""Dot review round 4 on fix/kiemdem-audit-20261229 @ 646bec4f.

F1 privacy/identity of a generation and of run files is enforced when READING (owner UID, no group/other bits,
   no hardlink alias, no symlinked ancestor inside the private roots), not only when creating.
F2 Drive version identity is bound: response id == fileId, mimeType, size of the binary DOCX (strict int),
   md5 format, full tuple equal before/after; Google Docs exports are not forced to a Drive size/md5.
F3 provenance: local consistency (marker copy inside the run) is separated from source lineage, which is only
   reported when an operator pin given OUTSIDE the run matches; a run never labels itself verified.
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path[:0] = [str(ROOT), str(TESTS)]
from kiemdem_fixtures import HEAD, SLOTS, docx_bytes, heading, make_run, need, q, rewrite_run, slot_hk, slot_name, tbl  # noqa: E402

need("lxml")
need("openpyxl")
import dl  # noqa: E402
import kd_manifest as km  # noqa: E402

POSIX = os.name == "posix"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
GDOC = "application/vnd.google-apps.document"
posix_only = pytest.mark.skipif(not POSIX, reason="POSIX owner/mode bits; Windows ACLs are UNKNOWN (documented HOLD)")


def run_py(cwd, *args):
    return subprocess.run([sys.executable, str(ROOT / "run.py"), *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")


def xl_py(*args):
    return subprocess.run([sys.executable, str(ROOT / "xl.py"), *map(str, args)], capture_output=True, text=True, encoding="utf-8")


class FakeDrive:
    """meta[fid] is returned by files().get().execute(); per_call(fid, n, m) may rewrite the n-th response."""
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


def listing(tag="v1", mime=DOCX):
    fs, blobs, meta = [], {}, {}
    for i, s in enumerate(SLOTS):
        fid = f"d{i:03d}"
        fs.append(dict(id=fid, name=slot_name(s), path=f"/1. TIỂU HỌC/LỚP 4/{slot_hk(s)}/{slot_name(s)}", mimeType=mime,
                       modifiedTime="2026-09-10T00:00:01Z" if tag == "v1" else "2026-09-10T00:00:02Z"))
        blobs[fid] = docx_bytes(heading("Test") + tbl(HEAD, q("1", body=f"cat {i} {tag}")))
        fs[-1]["version"] = "100" if tag == "v1" else "101"
        meta[fid] = {"id": fid, "mimeType": mime, "version": fs[-1]["version"], "modifiedTime": fs[-1]["modifiedTime"],
                     "md5Checksum": hashlib.md5(blobs[fid]).hexdigest(), "size": str(len(blobs[fid]))}
    return fs, blobs, meta


def build(tmp_path, tag="v1", drive=None, mime=DOCX, edit=None):
    fs, blobs, meta = listing(tag, mime)
    if edit:
        edit(fs, blobs, meta)
    return dl.build(drive or FakeDrive(meta), fs, out_dir=str(tmp_path / "g4"), manifest=str(tmp_path / "g4.json"),
                    fetch=lambda d, f, cap: blobs[f["id"]])


def gen_dir(tmp_path):
    entries = json.loads((tmp_path / "g4.json").read_text(encoding="utf-8"))
    return tmp_path / "g4" / "generations" / entries[0]["generation"]


def gen_run(tmp_path, *args):
    build(tmp_path)
    p = run_py(tmp_path, *args)
    assert p.returncode == 0, p.stderr
    (run_dir,) = [d for d in (tmp_path / "runs").iterdir() if d.is_dir()]
    return run_dir


def no_inputs(tmp_path):
    return not list((tmp_path / "runs").glob("*/inputs/*.docx")) if (tmp_path / "runs").exists() else True


def reseal(run_dir):
    env = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    (run_dir / "COMPLETE.json").write_text(json.dumps({"run_id": env["run_id"], "manifest_digest": env["manifest_digest"],
                                                       "result_digest": km.result_digest(env), "env_digest": km.env_digest(env)}),
                                           encoding="utf-8")


def run_sheet(xlsx):
    import openpyxl
    return {r[0].value: r[1].value for r in openpyxl.load_workbook(xlsx)["Run"].iter_rows()}


# ---------------- F1: privacy/identity enforced on read ----------------

def _mode(path, m):
    os.chmod(path, m)


DRIFT = {
    "gen_dir_0755": lambda t, g: _mode(g, 0o755),
    "docx_0644": lambda t, g: _mode(next(g.glob("*.docx")), 0o644),
    "marker_0644": lambda t, g: _mode(g / "GENERATION.json", 0o644),
    "gens_root_0755": lambda t, g: _mode(g.parent, 0o755),
    "docx_hardlink_alias": lambda t, g: os.link(next(g.glob("*.docx")), t / "alias.docx"),
    "marker_hardlink_alias": lambda t, g: os.link(g / "GENERATION.json", t / "alias.json"),
    "ancestor_symlink": lambda t, g: (os.rename(g.parent, t / "g4" / "real_gens"),
                                      os.symlink(t / "g4" / "real_gens", g.parent)),
    "marker_symlink": lambda t, g: (_mode(g, 0o700), shutil.copy(g / "GENERATION.json", t / "m.json"),
                                    _mode(g / "GENERATION.json", 0o600), os.unlink(g / "GENERATION.json"),
                                    os.symlink(t / "m.json", g / "GENERATION.json")),
}


@posix_only
@pytest.mark.parametrize("drift", sorted(DRIFT))
def test_generation_privacy_drift_is_refused_on_read_and_before_analysis(tmp_path, drift):
    build(tmp_path)
    DRIFT[drift](tmp_path, gen_dir(tmp_path))
    with pytest.raises(km.ManifestError, match="mode|hardlink|symlink|canonical|không đọc|không mở"):
        km.load_manifest(tmp_path / "g4.json", with_provenance=True)
    p = run_py(tmp_path)
    assert p.returncode != 0 and no_inputs(tmp_path)


@posix_only
def test_generation_owned_by_another_uid_is_refused(tmp_path, monkeypatch):
    build(tmp_path)
    real = os.getuid()
    monkeypatch.setattr(km.os, "getuid", lambda: real + 1)
    with pytest.raises(km.ManifestError, match="UID"):
        km.load_manifest(tmp_path / "g4.json")


@posix_only
@pytest.mark.parametrize("what", ["run_dir", "inputs_dir", "result", "manifest", "complete", "input_docx", "marker_copy",
                                  "input_hardlink"])
def test_run_file_privacy_drift_is_refused_and_old_workbook_kept(tmp_path, what):
    run_dir = gen_run(tmp_path)
    out = tmp_path / "out.xlsx"
    assert xl_py(run_dir, out).returncode == 0
    before = out.read_bytes()
    target = {"run_dir": run_dir, "inputs_dir": run_dir / "inputs", "result": run_dir / "result.json",
              "manifest": run_dir / "manifest.json", "complete": run_dir / "COMPLETE.json",
              "input_docx": next((run_dir / "inputs").iterdir()), "marker_copy": run_dir / "GENERATION.json"}.get(what)
    if what == "input_hardlink":
        os.link(next((run_dir / "inputs").iterdir()), tmp_path / "alias.docx")
    else:
        os.chmod(target, 0o755 if target.is_dir() else 0o644)
    p = xl_py(run_dir, out)
    assert p.returncode != 0 and re_any(p.stderr, "mode", "hardlink")
    assert out.read_bytes() == before


def re_any(text, *words):
    return any(w in text for w in words)


def test_fresh_generation_and_run_are_private(tmp_path):
    run_dir = gen_run(tmp_path)
    prov = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))["manifest_provenance"]
    assert prov["schema"] == "generation" and prov["privacy"] == km.PRIVACY
    assert (run_dir / "GENERATION.json").read_bytes() == (gen_dir(tmp_path) / "GENERATION.json").read_bytes()
    if POSIX:
        for p in [gen_dir(tmp_path), *gen_dir(tmp_path).iterdir(), run_dir / "GENERATION.json"]:
            assert stat.S_IMODE(os.stat(p).st_mode) & 0o077 == 0


# ---------------- F2: Drive version identity ----------------

def _all(field, value):
    def edit(fs, blobs, meta):
        for m in meta.values():
            m[field] = value
    return edit


def _one(fid, field, value):
    def edit(fs, blobs, meta):
        if value is None:
            meta[fid].pop(field, None)
        else:
            meta[fid][field] = value
    return edit


def _changes_after(field, value, fid="d005"):
    def per_call(f, n, m):
        if f == fid and n == 2:
            m[field] = value
        return m
    return per_call


BAD_META = {
    "id_different_all": dict(edit=_all("id", "different-file")),
    "size_wrong_all": dict(edit=_all("size", "123")),
    "id_missing": dict(edit=_one("d003", "id", None)),
    "mime_mismatch": dict(edit=_one("d003", "mimeType", "application/pdf")),
    "size_missing": dict(edit=_one("d003", "size", None)),
    "size_bool": dict(edit=_one("d003", "size", True)),
    "size_negative": dict(edit=_one("d003", "size", "-5")),
    "size_negative_int": dict(edit=_one("d003", "size", -5)),
    "size_zero": dict(edit=_one("d003", "size", "0")),
    "size_malformed": dict(edit=_one("d003", "size", "12a")),
    "size_float": dict(edit=_one("d003", "size", "1e3")),
    "size_over_cap": dict(edit=_one("d003", "size", str(64 * 1024 ** 3))),
    "md5_malformed": dict(edit=_one("d003", "md5Checksum", "XYZ")),
    "id_changes_before_after": dict(per_call=_changes_after("id", "other-file")),
    "size_changes_before_after": dict(per_call=_changes_after("size", "999")),
}


@pytest.mark.parametrize("case", sorted(BAD_META))
def test_bad_drive_identity_fails_and_keeps_old_pointer(tmp_path, case):
    build(tmp_path)
    old = (tmp_path / "g4.json").read_bytes()
    old_gens = sorted(os.listdir(tmp_path / "g4" / "generations"))
    spec = BAD_META[case]
    fs, blobs, meta = listing("v2")
    if spec.get("edit"):
        spec["edit"](fs, blobs, meta)
    with pytest.raises((km.ManifestError, Exception), match="id|size|mimeType|md5|đổi|giới hạn"):
        dl.build(FakeDrive(meta, spec.get("per_call")), fs, out_dir=str(tmp_path / "g4"), manifest=str(tmp_path / "g4.json"),
                 fetch=lambda d, f, cap: blobs[f["id"]])
    assert (tmp_path / "g4.json").read_bytes() == old
    assert sorted(os.listdir(tmp_path / "g4" / "generations")) == old_gens


def test_cached_bytes_must_match_drive_size(tmp_path):
    build(tmp_path)
    old = (tmp_path / "g4.json").read_bytes()
    with pytest.raises(km.ManifestError, match="size"):
        build(tmp_path, edit=_one("d002", "size", "17"))       # same modifiedTime + md5 -> cache path, size disagrees
    assert (tmp_path / "g4.json").read_bytes() == old


@pytest.mark.parametrize("gdoc_meta", ["no_size_no_md5", "quota_size_and_md5"])
def test_google_doc_export_is_not_forced_to_drive_size(tmp_path, gdoc_meta):
    def edit(fs, blobs, meta):
        for m in meta.values():
            m.pop("md5Checksum"); m.pop("size")
            if gdoc_meta == "quota_size_and_md5":
                m.update(size="5", md5Checksum="0" * 32)       # meaningless for an export: must not be used
    entries = build(tmp_path, mime=GDOC, edit=edit)
    assert len(entries) == 64 and all(e["md5Checksum"] is None for e in entries)
    km.load_manifest(tmp_path / "g4.json")


# ---------------- F3: provenance / source lineage ----------------

def _legacy_relabel(run_dir, marker=False):
    fake = "20261229T000000Z-abcdef123456"
    env = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    for e in man:
        e["generation"] = fake
    sha = "0" * 64
    if marker:
        # v1-shaped forged marker (no Drive version), consistent with the forged manifest
        raw = json.dumps({"schema": km.GEN_SCHEMA_V1, "generation": fake, "manifest_digest": km.canonical_digest(man),
                          "entries": [{"id": e["id"], "slot": e["slot"], "sha256": e["sha256"], "size": e["size"],
                                       "file": e["id"] + ".docx"} for e in man]}).encode()
        fd = os.open(run_dir / "GENERATION.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        sha = hashlib.sha256(raw).hexdigest()
    rewrite_run(run_dir, edit_manifest=lambda m: m.__setitem__(slice(None), man),
                # forger uses the current provenance shape (round 5: v1 marker <-> "generation-v1" + privacy_at_creation)
                edit_env=lambda e: e.update(manifest_provenance={"schema": "generation-v1", "generation": fake,
                                                                 "marker_sha256": sha, "privacy": km.PRIVACY,
                                                                 "privacy_at_creation": None}))
    reseal(run_dir)
    return sha


def test_legacy_run_relabelled_with_fake_generation_is_refused(tmp_path):
    run_dir = make_run(tmp_path)
    _legacy_relabel(run_dir)
    p = xl_py(run_dir, tmp_path / "o.xlsx")
    assert p.returncode != 0 and "GENERATION.json" in p.stderr
    assert not (tmp_path / "o.xlsx").exists()


def test_legacy_run_with_old_verified_flag_is_refused(tmp_path):
    run_dir = make_run(tmp_path)
    rewrite_run(run_dir, edit_env=lambda e: e.update(manifest_provenance={"schema": "legacy", "verified": True, "generation": None}))
    reseal(run_dir)
    assert xl_py(run_dir, tmp_path / "o.xlsx").returncode != 0


def test_forged_marker_and_hashes_is_never_labelled_verified(tmp_path):
    run_dir = make_run(tmp_path)
    sha = _legacy_relabel(run_dir, marker=True)
    p = xl_py(run_dir, tmp_path / "o.xlsx")                      # self-consistent forgery: only staging, never lineage
    assert p.returncode == 0, p.stderr
    sheet = run_sheet(tmp_path / "o.xlsx")
    assert sheet["source_lineage"].startswith("STAGING") and "CHƯA" in sheet["source_lineage"]
    env = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    p = xl_py(run_dir, tmp_path / "o2.xlsx", "--expect-marker-sha256", "a" * 64, "--expect-manifest-digest", env["manifest_digest"])
    assert p.returncode != 0 and "pin" in p.stderr and not (tmp_path / "o2.xlsx").exists()
    assert sha  # the forger's own marker sha is only accepted if the operator pin says so


def test_generation_run_lineage_only_from_external_pin(tmp_path):
    run_dir = gen_run(tmp_path)
    pin_sha = hashlib.sha256((gen_dir(tmp_path) / "GENERATION.json").read_bytes()).hexdigest()
    pin_dig = km.canonical_digest(json.loads((tmp_path / "g4.json").read_text(encoding="utf-8")))
    assert xl_py(run_dir, tmp_path / "a.xlsx").returncode == 0
    assert run_sheet(tmp_path / "a.xlsx")["source_lineage"].startswith("STAGING")
    p = xl_py(run_dir, tmp_path / "b.xlsx", "--expect-marker-sha256", pin_sha, "--expect-manifest-digest", pin_dig)
    assert p.returncode == 0, p.stderr
    assert run_sheet(tmp_path / "b.xlsx")["source_lineage"].startswith("khớp pin ngoài")
    assert xl_py(run_dir, tmp_path / "c.xlsx", "--expect-marker-sha256", pin_sha).returncode != 0      # pin half missing
    # forge inside the run (marker copy + manifest + hashes consistent): original pin blocks it
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    man[0]["modifiedTime"] = "2027-01-01T00:00:00Z"
    os.chmod(run_dir / "GENERATION.json", 0o600)
    marker = json.loads((run_dir / "GENERATION.json").read_text(encoding="utf-8"))
    marker["manifest_digest"] = km.canonical_digest(man)
    raw = json.dumps(marker).encode()
    (run_dir / "GENERATION.json").write_bytes(raw)
    def edit_env(e):
        e["manifest_provenance"].update(marker_sha256=hashlib.sha256(raw).hexdigest())
        for r in e["results"]:
            if r["slot"] == man[0]["slot"]:
                r["modified"] = man[0]["modifiedTime"]
    rewrite_run(run_dir, edit_manifest=lambda m: m.__setitem__(slice(None), man), edit_env=edit_env)
    reseal(run_dir)
    assert xl_py(run_dir, tmp_path / "d.xlsx").returncode == 0                                       # staging only
    p = xl_py(run_dir, tmp_path / "e.xlsx", "--expect-marker-sha256", pin_sha, "--expect-manifest-digest", pin_dig)
    assert p.returncode != 0 and "pin" in p.stderr


@pytest.mark.parametrize("tamper", ["missing", "changed", "wrong_generation", "mixed", "legacy_has_marker"])
def test_marker_copy_defects_are_refused(tmp_path, tamper):
    if tamper == "legacy_has_marker":
        run_dir = make_run(tmp_path)
        (run_dir / "GENERATION.json").write_bytes(b"{}")
        os.chmod(run_dir / "GENERATION.json", 0o600)
    else:
        run_dir = gen_run(tmp_path)
        mp = run_dir / "GENERATION.json"
        if tamper == "missing":
            mp.unlink()
        elif tamper == "changed":
            mp.write_bytes(mp.read_bytes().replace(b'"schema"', b'"schema" ', 1))
        elif tamper == "wrong_generation":
            rewrite_run(run_dir, edit_env=lambda e: e["manifest_provenance"].update(generation="20990101T000000Z-000000000000"))
            reseal(run_dir)
        elif tamper == "mixed":
            rewrite_run(run_dir, edit_manifest=lambda m: m[0].update(generation="20990101T000000Z-000000000000"))
            reseal(run_dir)
    p = xl_py(run_dir, tmp_path / "o.xlsx")
    assert p.returncode != 0 and not (tmp_path / "o.xlsx").exists()


def test_run_py_checks_operator_pin_before_analysis(tmp_path):
    build(tmp_path)
    good_sha = hashlib.sha256((gen_dir(tmp_path) / "GENERATION.json").read_bytes()).hexdigest()
    dig = km.canonical_digest(json.loads((tmp_path / "g4.json").read_text(encoding="utf-8")))
    p = run_py(tmp_path, "--expect-marker-sha256", "b" * 64, "--expect-manifest-digest", dig)
    assert p.returncode != 0 and "pin" in p.stderr and no_inputs(tmp_path)
    assert run_py(tmp_path, "--expect-marker-sha256", good_sha, "--expect-manifest-digest", dig).returncode == 0


def test_legacy_manifest_cannot_use_pin_or_require_generation(tmp_path):
    from kiemdem_fixtures import make_corpus
    make_corpus(tmp_path)
    assert run_py(tmp_path, "--require-generation").returncode != 0
    assert run_py(tmp_path, "--expect-marker-sha256", "a" * 64, "--expect-manifest-digest", "b" * 64).returncode != 0
    run_dir = make_run(tmp_path / "x")
    p = xl_py(run_dir, tmp_path / "o.xlsx", "--expect-marker-sha256", "a" * 64, "--expect-manifest-digest", "b" * 64)
    assert p.returncode != 0 and "legacy" in p.stderr


def test_input_bytes_tamper_on_generation_run_is_still_caught(tmp_path):
    run_dir = gen_run(tmp_path)
    f = next((run_dir / "inputs").iterdir())
    data = bytearray(f.read_bytes()); data[-20] ^= 1
    f.write_bytes(bytes(data))
    assert xl_py(run_dir, tmp_path / "o.xlsx").returncode != 0
