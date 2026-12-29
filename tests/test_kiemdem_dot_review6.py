"""Dot review round 6 on fix/kiemdem-audit-20261229 @ d61b6b44 – evidence from a real DOCX (kept private by Dot).

A count header such as "2 Câu" / "8 Câu" in the STT column of a NEW table was taken for a headerless continuation
of the previous table (STT_START matched it, comp compared with startswith), so Quiz CB and Quiz NC merged and the
header row was counted as a question. Header recognition now runs before any continuation decision; a real header
always starts a separate table and is never a question; continuation needs the exact same component + level.
"""
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path[:0] = [str(ROOT), str(TESTS)]
from kiemdem_fixtures import HEAD, IN_TIME, LATE, docx_bytes, heading, need, q, r, tbl, tc, tr  # noqa: E402

need("lxml")
import kd  # noqa: E402


def H(n=2):
    return tr(tc(r(f"{n} Câu")), tc(r("Hoạt động")), tc(r("Câu hỏi")))


def run(body):
    a = kd.analyze(docx_bytes(body))
    return a, [(x["comp"], x["stt"]) for x in a["questions"]], [(t["comp"], t["expect"], t["counted"], t.get("joined")) for t in a["tables"]]


def notes(a):
    return " ".join(a.get("file_notes") or [])


def test_dot_repro_count_header_cb_nc():
    body = (heading("Quiz – Cơ bản") + tbl(H(), q("1", body="alpha"), q("2", body="bravo"))
            + heading("Quiz – Nâng cao") + tbl(H(), q("1", body="charlie"), q("2", body="delta")))
    a, qs, tabs = run(body)
    assert qs == [("Quiz CB", "1"), ("Quiz CB", "2"), ("Quiz NC", "1"), ("Quiz NC", "2")]
    assert tabs == [("Quiz CB", 2, 2, None), ("Quiz NC", 2, 2, None)]
    assert not [s for _, s in qs if "câu" in s.lower()]


def test_eight_question_header_cb_nc():
    cb = [q(str(i), body=f"cb{i}") for i in range(1, 9)]
    nc = [q(str(i), body=f"nc{i}") for i in range(1, 9)]
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(H(8), *cb) + heading("Quiz – Nâng cao") + tbl(H(8), *nc))
    assert tabs == [("Quiz CB", 8, 8, None), ("Quiz NC", 8, 8, None)] and len(qs) == 16


def test_same_component_new_header_is_a_separate_table():
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(H(), q("1", body="a"), q("2", body="b"))
                      + tbl(H(), q("1", body="c"), q("2", body="d")))
    assert tabs == [("Quiz CB", 2, 2, None), ("Quiz CB", 2, 2, None)] and len(qs) == 4


def test_new_header_with_different_columns_uses_its_own_column_map():
    h2 = tr(tc(r("2 Câu")), tc(r("Câu hỏi")), tc(r("Hoạt động")))
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(H(), q("1", body="a"), q("2", body="b"))
                      + tbl(h2, tr(tc(r("1")), tc(r("body x")), tc(r("Read."))), tr(tc(r("2")), tc(r("body y")), tc(r("Read.")))))
    assert [t[:3] for t in tabs] == [("Quiz CB", 2, 2), ("Quiz CB", 2, 2)] and len(qs) == 4


def test_standard_stt_header_tables_stay_separate():
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(HEAD, q("1"), q("2")) + heading("Quiz – Nâng cao") + tbl(HEAD, q("1", body="x"), q("2", body="y")))
    assert [t[:3] for t in tabs] == [("Quiz CB", None, 2), ("Quiz NC", None, 2)]


def test_genuine_headerless_split_is_still_joined():
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(H(4), q("1", body="a"), q("2", body="b")) + tbl(q("3", body="c"), q("4", body="d")))
    assert tabs == [("Quiz CB", 4, 4, ["3Re"])]   # joined = first 3 chars of the joined row (existing format) and [s for _, s in qs] == ["1", "2", "3", "4"]


def test_headerless_table_after_level_change_is_not_joined_or_invented():
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(H(), q("1", body="a"), q("2", body="b"))
                      + heading("Quiz – Nâng cao") + tbl(q("1", body="c"), q("2", body="d")))
    assert tabs == [("Quiz CB", 2, 2, None)] and len(qs) == 2
    assert "Quiz NC" in notes(a) and "cần xác minh" in notes(a)


def test_repeated_header_row_inside_a_table_is_not_a_question():
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(H(3), q("1", body="a"), q("2", body="b"), H(3), q("3", body="c")))
    assert [s for _, s in qs] == ["1", "2", "3"] and tabs == [("Quiz CB", 3, 3, None)]
    assert "tiêu đề lặp" in notes(a)


def test_deleted_repeated_header_row_is_not_a_bo_record():
    hdel = tr(tc(r("2 Câu")), tc(r("Hoạt động")), tc(r("Câu hỏi")), rev="del", date=IN_TIME)
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(H(), q("1", body="a"), hdel, q("2", body="b")))
    assert [s for _, s in qs] == ["1", "2"] and all(x["group"] != "BỎ" for x in a["questions"])


def test_late_header_on_new_level_table_does_not_create_questions():
    hlate = tr(tc(r("2 Câu")), tc(r("Hoạt động")), tc(r("Câu hỏi")), rev="ins", date=LATE)
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(H(), q("1", body="a"), q("2", body="b"))
                      + heading("Quiz – Nâng cao") + tbl(hlate, q("1", body="c"), q("2", body="d")))
    assert tabs == [("Quiz CB", 2, 2, None)] and len(qs) == 2 and "Quiz NC" in notes(a)


def test_count_header_differs_from_real_rows_is_reported_not_padded():
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(H(3), q("1", body="a"), q("2", body="b")))
    assert tabs == [("Quiz CB", 3, 2, None)] and len(qs) == 2


def test_question_stt_written_as_cau_n_is_not_a_header():
    a, qs, tabs = run(heading("Quiz – Cơ bản") + tbl(HEAD, q("Câu 1", body="the question"), q("Câu 2", body="another question")))
    assert [s for _, s in qs] == ["Câu 1", "Câu 2"] and tabs == [("Quiz CB", None, 2, None)]
