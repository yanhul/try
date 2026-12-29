"""Regression tests for the GlobalSpeak 4 edit-count pipeline (kd.py, xl.py, run.py, dl.py, gd.py).

Synthetic DOCX only; no Drive access. Each test pins one bug class found in the audit.
"""
import ast
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kiemdem_fixtures import need  # noqa: E402

lxml = need("lxml")
from lxml import etree  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import kd  # noqa: E402

W = kd.W
NS = f'xmlns:w="{W}"'


def run(text, color=None, strike=False):
    rpr = ""
    if color or strike:
        rpr = "<w:rPr>" + (f'<w:color w:val="{color}"/>' if color else "") + ("<w:strike/>" if strike else "") + "</w:rPr>"
    return f'<w:r>{rpr}<w:t xml:space="preserve">{text}</w:t></w:r>'


def deleted(text, date):
    return f'<w:del w:id="9" w:author="a" w:date="{date}"><w:r><w:delText>{text}</w:delText></w:r></w:del>'


def inserted(inner, date):
    return f'<w:ins w:id="8" w:author="a" w:date="{date}">{inner}</w:ins>'


def cell(*runs):
    return "<w:tc><w:p>" + "".join(runs) + "</w:p></w:tc>"


def table(rows):
    head = "<w:tr>" + cell(run("STT")) + cell(run("Câu hỏi")) + "</w:tr>"
    return "<w:tbl>" + head + "".join("<w:tr>" + cell(run(stt)) + cell(*body) + "</w:tr>" for stt, body in rows) + "</w:tbl>"


def make_docx(path, body, prolog=""):
    xml = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>{prolog}<w:document {NS}><w:body>{body}</w:body></w:document>'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", xml)
    return str(path)


def ri(ins=None, dl=None, strike=False, color=None):
    return dict(t="x", color=color, strike=strike, hl=None, img=False, nimg=0, ins=ins, dl=dl)


# ---------- Track Changes dates are compared as instants, not strings ----------

def test_deadline_is_end_of_15_september_vietnam_time():
    # DECIDED-BY-AGENT (owner may override): Quy dinh v05 deadline read as Asia/Ho_Chi_Minh
    # DECIDED-BY-AGENT, tightened by the Dot review: "end of 15/09 VN" = exclusive cutoff 16/09 00:00 +07:00
    assert kd.CUTOFF_TS.isoformat() == "2026-09-15T17:00:00+00:00"


@pytest.mark.parametrize("date", [
    "2026-09-15T23:59:59.900+07:00",  # moved from the 'late' list: the whole of 15/09 VN is inside (exclusive cutoff)
    "2026-09-15T23:00:00+07:00",
    "2026-09-15T16:00:00Z",           # = 23:00 VN, inside
    "2026-09-15T23:59:58.900+07:00",  # fractional seconds, still inside
    "2026-09-15T10:00:00z",
])
def test_insert_dates_inside_deadline_are_counted(date):
    assert kd.classify_run(ri(ins=date))[0] == "new"


@pytest.mark.parametrize("date", ["2026-09-16T00:00:00+07:00", "2026-09-15T17:00:00Z", "2026-09-16T01:00:00+07:00"])
def test_insert_dates_after_deadline_are_excluded(date):
    assert kd.classify_run(ri(ins=date)) == (None, "ins_late")


def test_naive_or_garbage_date_is_flagged_not_guessed():
    for bad in ("2026-09-20T10:00:00", "not-a-date", ""):
        st, flag = kd.classify_run(ri(ins=bad))
        assert (st, flag) == ("new", "nodate"), bad


# ---------- state at the deadline ----------

def test_inserted_in_time_then_deleted_late_was_new_at_deadline():
    assert kd.classify_run(ri(ins="2026-09-01T00:00:00Z", dl="2026-09-20T00:00:00Z"))[0] == "new"


def test_expert_colored_text_deleted_late_is_still_new():
    assert kd.classify_run(ri(color="9900ff", dl="2026-09-20T00:00:00Z"))[0] == "new"


def test_struck_text_deleted_late_is_gone():
    assert kd.classify_run(ri(strike=True, dl="2026-09-20T00:00:00Z"))[0] == "gone"


def test_unchanged_behaviour_for_plain_cases():
    assert kd.classify_run(ri()) == ("old", None)
    assert kd.classify_run(ri(dl="2026-09-01T00:00:00Z")) == ("gone", None)
    assert kd.classify_run(ri(dl="2026-09-20T00:00:00Z")) == ("old", "del_late")
    assert kd.classify_run(ri(dl="")) == ("gone", "nodate")
    assert kd.classify_run(ri(ins="2026-09-01T00:00:00Z")) == ("new", "ins")


# ---------- tracked moves count like delete / insert ----------

def test_moved_text_is_not_counted_twice():
    xml = (f'<w:p {NS}><w:moveFrom w:id="1" w:author="a" w:date="2026-09-01T00:00:00Z"><w:r><w:t>old place</w:t></w:r></w:moveFrom>'
           f'<w:moveTo w:id="2" w:author="a" w:date="2026-09-01T00:00:00Z"><w:r><w:t>new place</w:t></w:r></w:moveTo></w:p>')
    p = etree.fromstring(xml)
    states = [kd.classify_run(kd.run_info(r))[0] for r in p.iter(kd.q("r"))]
    assert states == ["gone", "new"]


# ---------- untrusted DOCX XML ----------

def test_docx_with_external_entity_is_refused(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-TOKEN", encoding="utf-8")
    prolog = f'<!DOCTYPE w:document [<!ENTITY x SYSTEM "file://{secret}">]>'
    body = "<w:p><w:r><w:t>Test</w:t></w:r></w:p>" + table([("1", [run("&x;")])])
    path = make_docx(tmp_path / "xxe.docx", body, prolog)
    with pytest.raises(ValueError, match="DOCTYPE"):
        kd.analyze(path)


def test_plain_docx_still_parses(tmp_path):
    body = "<w:p><w:r><w:t>Test</w:t></w:r></w:p>" + table([
        ("1", [run("Listen and choose."), run(" new", color="9900ff")]),
        ("2", [run("Look and say.")]),
    ])
    res = kd.analyze(make_docx(tmp_path / "ok.docx", body))
    groups = [(q["stt"], q["group"]) for q in res["questions"]]
    assert groups == [("1", "SỬA Text"), ("2", "KHÔNG SỬA")]


# ---------- crash robustness ----------

def test_continuation_table_with_only_late_rows_does_not_crash(tmp_path):
    late = "2026-10-01T00:00:00Z"
    cont = ("<w:tbl><w:tr>" + cell(inserted(run("2"), late)) + cell(inserted(run("added late"), late)) + "</w:tr></w:tbl>")
    body = "<w:p><w:r><w:t>Test</w:t></w:r></w:p>" + table([("1", [run("Read and match.")])]) + cont
    res = kd.analyze(make_docx(tmp_path / "cont.docx", body))
    assert [q["stt"] for q in res["questions"]] == ["1"]


def test_grid_values_without_val_do_not_crash():
    tr = etree.fromstring(f'<w:tr {NS}><w:trPr><w:gridBefore/></w:trPr><w:tc><w:tcPr><w:gridSpan/></w:tcPr><w:p/></w:tc></w:tr>')
    assert [c[0] for c in kd.row_cells(tr)] == [0]


# ---------- xl.py ----------

need("openpyxl")


sys.path.insert(0, str(ROOT / "tests"))
from kiemdem_fixtures import make_run, rewrite_run  # noqa: E402


def _xl(run_dir, out, optimize=False):
    cmd = [sys.executable] + (["-O"] if optimize else []) + [str(ROOT / "xl.py"), str(run_dir), str(out)]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")


def test_xl_text_starting_with_equals_is_not_a_formula(tmp_path):
    from openpyxl import load_workbook
    # the '=' text must come from a real DOCX (xl.py re-analyses the pinned inputs; a tampered result is refused)
    from kiemdem_fixtures import HEAD, heading, q, tbl
    run_dir = make_run(tmp_path, lambda s, i: heading("Test") + tbl(HEAD, q('=1+HYPERLINK("http://x","y")' if i == 0 else "1", body=f"cat {i}")))
    p = _xl(run_dir, tmp_path / "out.xlsx")
    assert p.returncode == 0, p.stderr
    ws = load_workbook(tmp_path / "out.xlsx")["Chi tiết"]
    c = ws.cell(row=2, column=6)
    assert c.value.startswith("=") and c.data_type == "s"


def test_xl_unknown_semester_path_stops(tmp_path):
    run_dir = make_run(tmp_path)
    def hk_i(man):
        man[0]["path"] = man[0]["path"].replace("HK 1", "HKI")
    rewrite_run(run_dir, edit_manifest=hk_i)
    p = _xl(run_dir, tmp_path / "out.xlsx")
    assert p.returncode != 0 and "HK" in p.stderr
    assert not (tmp_path / "out.xlsx").exists()


def test_xl_invariants_hold_under_python_O(tmp_path):
    run_dir = make_run(tmp_path)
    rewrite_run(run_dir, edit_env=lambda env: env["results"][1]["questions"][0].update(qid=env["results"][0]["questions"][0]["qid"]))
    p = _xl(run_dir, tmp_path / "out.xlsx", optimize=True)   # duplicate question id
    assert p.returncode != 0 and "ID" in p.stderr
    assert not (tmp_path / "out.xlsx").exists()


# ---------- whole bug classes, checked statically on the scripts ----------

SCRIPTS = ["kd.py", "kd_zip.py", "kd_manifest.py", "kd_runner.py", "dl.py", "xl.py", "run.py", "gd.py"]


def _calls(name):
    tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)]


@pytest.mark.parametrize("name", SCRIPTS)
def test_text_files_are_opened_as_utf8(name):
    # Vietnamese JSON/paths break under the Windows locale codec (cp1252/cp1258).
    for c in _calls(name):
        if isinstance(c.func, ast.Name) and c.func.id == "open":
            mode = c.args[1].value if len(c.args) > 1 and isinstance(c.args[1], ast.Constant) else "r"
            if "b" in mode:
                continue
            assert any(k.arg == "encoding" for k in c.keywords), f"{name}:{c.lineno} open() without encoding"


@pytest.mark.parametrize("name", SCRIPTS)
def test_no_assert_used_as_a_gate(name):
    tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
    assert not [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Assert)]


@pytest.mark.parametrize("name", ["kd.py"])
def test_xml_is_never_parsed_with_the_default_parser(name):
    for c in _calls(name):
        if isinstance(c.func, ast.Attribute) and c.func.attr == "fromstring" and getattr(c.func.value, "id", "") == "etree":
            assert len(c.args) >= 2, f"{name}:{c.lineno} etree.fromstring without hardened parser"


def test_secrets_and_downloads_are_gitignored():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    for pat in ("service_account.json", "files.json", "g4/"):
        assert pat in ignored
