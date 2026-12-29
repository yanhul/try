"""Algorithm-level regression tests for kd.py / xl.py (second audit pass).

Each test builds a synthetic DOCX that isolates one counting rule and checks what the
pipeline computes against what the rule says it should compute.
"""
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kiemdem_fixtures import need  # noqa: E402

need("lxml")
from lxml import etree  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import kd  # noqa: E402

W = kd.W
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
NS = f'xmlns:w="{W}" xmlns:mc="{MC}" xmlns:wps="{WPS}"'
IN_TIME = "2026-09-01T00:00:00Z"
LATE = "2026-10-01T00:00:00Z"


def r(text, color=None, strike=False, extra=""):
    props = (f'<w:color w:val="{color}"/>' if color else "") + ("<w:strike/>" if strike else "") + extra
    rpr = f"<w:rPr>{props}</w:rPr>" if props else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{text}</w:t></w:r>'


def ins(inner, date=IN_TIME):
    return f'<w:ins w:id="1" w:author="a" w:date="{date}">{inner}</w:ins>'


def dele(text, date=IN_TIME):
    return f'<w:del w:id="2" w:author="a" w:date="{date}"><w:r><w:delText xml:space="preserve">{text}</w:delText></w:r></w:del>'


def tc(*runs):
    return "<w:tc><w:p>" + "".join(runs) + "</w:p></w:tc>"


def heading(text):
    return f"<w:p>{r(text)}</w:p>"


def table(rows, header=("STT", "Hoạt động", "Câu hỏi")):
    head = "<w:tr>" + "".join(tc(r(h)) for h in header) + "</w:tr>"
    body = ""
    for row in rows:
        body += "<w:tr>" + "".join(tc(*(c if isinstance(c, (list, tuple)) else [c])) for c in row) + "</w:tr>"
    return "<w:tbl>" + head + body + "</w:tbl>"


def docx(tmp_path, body, styles=None, name="t.docx"):
    xml = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {NS}><w:body>{body}</w:body></w:document>'
    p = tmp_path / name
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("word/document.xml", xml)
        if styles:
            z.writestr("word/styles.xml", f'<w:styles xmlns:w="{W}">{styles}</w:styles>')
    return kd.analyze(str(p))


def qs(res):
    return [(q["comp"], q["stt"], q["group"]) for q in res["questions"]]


# A1 – run fragments are joined with spaces: "R" + "ead" -> "r ead", verbs/modes not detected
def test_split_runs_keep_words_whole_and_detect_form_change(tmp_path):
    old_act = [r("Ma", strike=True), r("tch.", strike=True)]
    new_act = [r("Cho", color="9900ff"), r("ose.", color="9900ff")]
    res = docx(tmp_path, heading("Test") + table([[r("1"), old_act + new_act, r("cat dog")]]))
    q = res["questions"][0]
    assert q["act"] == "Choose."
    assert q["group"] == "THAY DẠNG"


def test_tab_and_break_inside_run_separate_words():
    run = etree.fromstring(f'<w:r {NS}><w:t>Listen</w:t><w:tab/><w:t>and</w:t><w:br/><w:t>match</w:t></w:r>')
    assert kd.run_info(run)["t"] == "Listen and match"


# A3 – textbox in mc:AlternateContent is counted three times (Choice + Fallback + inner runs)
def test_textbox_text_and_image_counted_once(tmp_path):
    box = f'<w:txbxContent><w:p>{r("hello", color="9900ff")}</w:p></w:txbxContent>'
    run = (f'<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wps:txbx>{box}</wps:txbx></w:drawing></mc:Choice>'
           f'<mc:Fallback><w:pict><wps:txbx>{box}</wps:txbx></w:pict></mc:Fallback></mc:AlternateContent></w:r>')
    root = kd.unwrap(etree.fromstring(f'<w:tbl {NS}><w:tr><w:tc><w:p>{run}{r("world")}</w:p></w:tc></w:tr></w:tbl>'))
    runs = [x for x in kd.cell_runs(root.find(".//" + kd.q("tc"))) if not x.get("br")]
    assert sorted(x["t"] for x in runs if x["t"]) == ["hello", "world"]
    assert sum(x["nimg"] for x in runs) == 1


# A2 – Track Changes rewrite (no colour) never reaches the MỚI ratio
def test_track_changes_full_rewrite_is_new(tmp_path):
    cells = [r("1"), r("Read."), [dele("The old sentence here."), ins(r("A completely new sentence."))]]
    q = docx(tmp_path, heading("Test") + table([cells]))["questions"][0]
    assert q["ty_le_viet_moi"] >= 80      # instruction "Read." is old content in the denominator
    assert q["group"] == "MỚI"


# A5 – deleting only whitespace marks the question as edited, adding whitespace does not
def test_whitespace_only_changes_are_symmetric(tmp_path):
    a = docx(tmp_path, heading("Test") + table([[r("1"), r("Read."), [r("cat"), dele(" "), r(" dog")]]]), name="a.docx")
    b = docx(tmp_path, heading("Test") + table([[r("1"), r("Read."), [r("cat "), ins(r(" ")), r("dog")]]]), name="b.docx")
    assert a["questions"][0]["group"] == b["questions"][0]["group"] == "KHÔNG SỬA"


# A4 – a question starts only when the STT cell is < 12 chars: a longer note merges two questions
def test_long_stt_note_still_starts_a_question(tmp_path):
    rows = [[r("1"), r("Read."), r("cat")], [r("2 (Câu 10 cũ, đổi chỗ)"), r("Read."), r("dog")]]
    res = docx(tmp_path, heading("Test") + table(rows))
    assert [q["stt"][:1] for q in res["questions"]] == ["1", "2"]


# A4b – an unnumbered row before question 1 (example) becomes a counted question
def test_example_row_before_first_question_is_not_counted(tmp_path):
    rows = [[r("Ví dụ"), r("Read."), r("example")], [r("1"), r("Read."), r("cat")]]
    res = docx(tmp_path, heading("Test") + table(rows))
    assert [q["stt"] for q in res["questions"]] == ["1"]
    assert any("trước câu" in n for n in res["file_notes"])


# A6 – continuation table whose first STT carries a note is silently dropped
def test_continuation_table_with_annotated_stt_is_kept(tmp_path):
    first = table([[r("1"), r("Read."), r("cat")]])
    cont = "<w:tbl><w:tr>" + tc(r("2 (Câu 5 cũ)")) + tc(r("Read.")) + tc(r("dog")) + "</w:tr></w:tbl>"
    res = docx(tmp_path, heading("Test") + first + cont)
    assert len(res["questions"]) == 2
    assert res["tables"][0]["counted"] == 2


def test_table_without_recognisable_header_is_reported(tmp_path):
    orphan = "<w:tbl><w:tr>" + tc(r("1")) + tc(r("Read.")) + "</w:tr></w:tbl>"
    res = docx(tmp_path, heading("Vocabulary") + orphan)
    assert res["questions"] == []
    assert any("không nhận diện" in n for n in res["file_notes"])


# A7 – CB/NC marker on the same line as the component heading is lost
@pytest.mark.parametrize("line,sub", [("Quiz – Nâng cao", "NC"), ("Quiz (bộ CB)", "CB")])
def test_level_marker_on_component_heading(tmp_path, line, sub):
    res = docx(tmp_path, heading(line) + table([[r("1"), r("Read."), r("cat")]]))
    assert res["questions"][0]["comp"] == f"Quiz {sub}"


# A8 – NC question marked TRÙNG CB only because the instruction text matches
def test_same_instruction_alone_is_not_a_duplicate(tmp_path):
    img = '<w:r><w:drawing/></w:r>'
    body = (heading("Quiz CB") + table([[r("1"), r("Look and say."), img]]) +
            heading("Quiz NC") + table([[r("1"), r("Look and say."), img + img]]))
    groups = [q["group"] for q in docx(tmp_path, body)["questions"]]
    assert "TRÙNG CB" not in groups


def test_real_duplicate_still_detected(tmp_path):
    body = (heading("Quiz CB") + table([[r("1"), r("Read."), r("The cat is on the mat.")]]) +
            heading("Quiz NC") + table([[r("1"), r("Read."), r("The cat is on the mat.")]]))
    groups = [q["group"] for q in docx(tmp_path, body)["questions"]]
    assert groups == ["KHÔNG SỬA", "TRÙNG CB"]


# A9 – formatting state at the deadline
def test_hidden_text_is_not_content(tmp_path):
    q = docx(tmp_path, heading("Test") + table([[r("1"), r("Read."), [r("cat"), r("note", color="9900ff", extra="<w:vanish/>")]]]))["questions"][0]
    assert q["group"] == "KHÔNG SỬA"


def test_colour_applied_after_deadline_is_not_new():
    late = f'<w:rPrChange w:id="3" w:author="a" w:date="{LATE}"><w:rPr/></w:rPrChange>'
    run = etree.fromstring(f'<w:r {NS}><w:rPr><w:color w:val="9900ff"/>{late}</w:rPr><w:t>x</w:t></w:r>')
    assert kd.classify_run(kd.run_info(run))[0] == "old"


def test_colour_from_character_style_is_new(tmp_path):
    styles = ('<w:style w:type="character" w:styleId="Base"><w:rPr><w:color w:val="9900FF"/></w:rPr></w:style>'
              '<w:style w:type="character" w:styleId="Expert"><w:basedOn w:val="Base"/></w:style>')
    run = '<w:r><w:rPr><w:rStyle w:val="Expert"/></w:rPr><w:t>a brand new sentence written by the expert</w:t></w:r>'
    q = docx(tmp_path, heading("Test") + table([[r("1"), r("Read."), run]]), styles=styles)["questions"][0]
    assert q["group"] == "MỚI"


# xl.py – lesson order: U10 L1 (key 101) collides with Review 1 (key 101) and HK is ignored
need("openpyxl")


def test_xl_orders_by_semester_then_lesson(tmp_path):
    from openpyxl import load_workbook
    sys.path.insert(0, str(ROOT / "tests"))
    from kiemdem_fixtures import make_run
    run_dir = make_run(tmp_path)
    p = subprocess.run([sys.executable, str(ROOT / "xl.py"), str(run_dir), str(tmp_path / "o.xlsx")], capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, p.stderr
    ws = load_workbook(tmp_path / "o.xlsx")["Theo Lesson"]
    order = []
    for c in ws.iter_rows(min_row=2, values_only=True):
        if (c[0], c[1]) not in order:
            order.append((c[0], c[1]))
    # U10 L1 (old key 101) must not collide with Review 1 (101); HK1 rows (units then reviews) before HK2
    assert order.index(("HK1", "Unit 2")) < order.index(("HK1", "Review 1")) < order.index(("HK2", "Unit 11"))
    assert order.index(("HK1", "Unit 10")) < order.index(("HK1", "Review 1"))
    assert [o[0] for o in order] == sorted(o[0] for o in order)


# B9 – a question whose only content (images) was deleted is a dropped question, not THAY DẠNG
def test_question_with_all_images_deleted_is_dropped(tmp_path):
    gone_img = f'<w:del w:id="5" w:author="a" w:date="{IN_TIME}"><w:r><w:drawing/></w:r></w:del>'
    q = docx(tmp_path, heading("Test") + table([[r("1"), [], gone_img]]))["questions"][0]
    assert q["group"] == "BỎ"


# B2 – an image described by green-highlighted text is still an image: replacing it with a
# real picture is not "Bổ sung hình" (form change)
def test_image_placeholder_counts_as_existing_image(tmp_path):
    placeholder = r("[tranh con mèo]", strike=True, extra='<w:highlight w:val="green"/>')
    new_img = ins('<w:r><w:drawing/></w:r>')
    q = docx(tmp_path, heading("Test") + table([[r("1"), r("Look and say."), [placeholder, new_img, r("cat")]]]))["questions"][0]
    assert q["group"] == "SỬA Hình ảnh/Audio"
    assert "Bổ sung hình" not in q["notes"]


# C12 – a heading that was deleted/struck before the deadline must not switch the component
@pytest.mark.parametrize("gone_heading", [
    "<w:p>" + dele("Game") + "</w:p>",
    "<w:p>" + r("Game", strike=True) + "</w:p>",
])
def test_deleted_heading_does_not_switch_component(tmp_path, gone_heading):
    body = heading("Test") + table([[r("1"), r("Read."), r("cat")]]) + gone_heading + table([[r("2"), r("Read."), r("dog")]])
    assert [q["comp"] for q in docx(tmp_path, body)["questions"]] == ["Test", "Test"]


# Property: Word splits runs arbitrarily (spell-check, rsid). Splitting any run into fragments
# with identical formatting must never change any result.
import random  # noqa: E402

TEMPLATES = [
    [("Listen and choose.", {}), ("cat dog", {})],
    [("Match.", {"strike": True}), ("Choose.", {"color": "9900ff"}), ("the red cat", {})],
    [("Read and complete.", {}), ("old words here", {"del": True}), ("brand new words", {"ins": True})],
    [("Look and say.", {}), ("a cat", {"color": "0000ff"}), ("sits", {})],
]


def _frag(text, fmt, rng):
    cuts = sorted(rng.sample(range(1, len(text)), min(3, len(text) - 1))) if len(text) > 1 else []
    parts = [text[i:j] for i, j in zip([0] + cuts, cuts + [len(text)], strict=True)]
    out = ""
    for part in parts:
        if fmt.get("del"):
            out += dele(part)
        elif fmt.get("ins"):
            out += ins(r(part))
        else:
            out += r(part, color=fmt.get("color"), strike=fmt.get("strike", False))
    return out


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("ti", range(len(TEMPLATES)))
def test_result_is_invariant_under_run_fragmentation(tmp_path, ti, seed):
    rng = random.Random(seed)
    act, *cells = TEMPLATES[ti]
    one = lambda t, f: dele(t) if f.get("del") else ins(r(t)) if f.get("ins") else r(t, color=f.get("color"), strike=f.get("strike", False))
    whole = [r("1"), one(*act), "".join(one(t, f) for t, f in cells)]
    split = [r("1"), _frag(act[0], act[1], rng), "".join(_frag(t, f, rng) for t, f in cells)]
    a = docx(tmp_path, heading("Test") + table([whole]), name="whole.docx")["questions"]
    b = docx(tmp_path, heading("Test") + table([split]), name="split.docx")["questions"]
    assert a == b


# OD-8 DECIDED-BY-AGENT: an instruction cell merged vertically over several questions belongs to each of them
def test_merged_instruction_edit_counts_for_every_covered_question(tmp_path):
    def vm(kind, *runs):
        attr = "" if kind == "c" else ' w:val="restart"'
        return f"<w:tc><w:tcPr><w:vMerge{attr}/></w:tcPr><w:p>" + "".join(runs) + "</w:p></w:tc>"
    head = "<w:tr>" + tc(r("STT")) + tc(r("Hoạt động")) + tc(r("Câu hỏi")) + "</w:tr>"
    row1 = "<w:tr>" + tc(r("1")) + vm("r", r("Ma", strike=True), r("tch.", strike=True), r("Choose.", color="9900ff")) + tc(r("cat")) + "</w:tr>"
    row2 = "<w:tr>" + tc(r("2")) + vm("c") + tc(r("dog")) + "</w:tr>"
    res = docx(tmp_path, heading("Test") + "<w:tbl>" + head + row1 + row2 + "</w:tbl>")
    assert [(q["stt"], q["group"]) for q in res["questions"]] == [("1", "THAY DẠNG"), ("2", "THAY DẠNG")]
    assert res["questions"][1]["act"] == "Choose."


# OD-3, superseded by the Dot review: the decompression cap is ON by default (provisional staging values)
# and enforced on the real stream; the explicit override still works.
def test_xml_size_cap_is_on_by_default_and_overridable(tmp_path, monkeypatch):
    import kd_zip
    path = tmp_path / "big.docx"
    body = heading("Test") + table([[r("1"), r("Read."), r("x" * 5000)]])
    docx(tmp_path, body, name="big.docx")
    monkeypatch.delenv("KD_MAX_XML_BYTES", raising=False)
    assert kd_zip.limits()["xml_entry"] == kd_zip.DEFAULTS["xml_entry"] > 0
    monkeypatch.setenv("KD_MAX_XML_BYTES", "1000")
    with pytest.raises(ValueError, match="XML|giới hạn"):
        kd.analyze(str(path))
