"""Tests for the fsk-rules web build chunker.

The pages below mirror the markup of ``node tools/web.ts`` in fsk-rules:
numbered headings with a permalink anchor, chips as ``data-document-chip``
spans, and later-year requirements as ``blockquote[data-chip-quote]``.
"""

from __future__ import annotations

import json

import pytest

from src.chunker import MAX_TOKENS, _token_count
from src.fsk_rules_chunker import chunk_fsk_rules, collection_name

ANCHOR = '<a class="header-anchor" href="#x" aria-label="Permalink to this heading">​</a>'
CHIP = '<span data-document-chip="{0}" style="display:inline-block"><span>{0}</span></span>'


def _page(title: str, body: str) -> str:
    return (
        f"<html><head><title>{title} | 2027 Formula Student Korea 규정</title></head>"
        f'<body><div class="document-content">{body}</div></body></html>'
    )


def _h(level: int, id_: str, text: str) -> str:
    return f'<h{level} id="{id_}" tabindex="-1">{text}{ANCHOR}</h{level}>'


A_1 = _page(
    "A 1 대회 개요",
    _h(1, "a", "A 운영 규정")
    + _h(2, "a-1", "A 1 대회 개요")
    + _h(3, "a-1-1", "A 1.1 대회 목적")
    + _h(4, "a-1-1-1", "A 1.1.1")
    + "<p>본 대회는 대학생 팀이 경쟁하도록 하는 것을 목적으로 한다.</p>"
    + _h(4, "a-1-1-2", "A 1.1.2")
    + "<p>대회는 다음 등급으로 구분된다.</p>"
    + f"<ul><li>{CHIP.format('CF')} 엔진 시동<ul><li>하위 항목</li></ul></li><li>전기포뮬러(EF)</li></ul>",
)

T_1 = _page(
    "T 1 정의",
    _h(1, "t", "T 공통 기술 사항")
    + _h(2, "t-1", "T 1 정의")
    + _h(3, "t-1-1", "T 1.1 섀시 정의")
    + _h(4, "t-1-1-1", "T 1.1.1")
    + "<table><caption>표 1: 튜브 규격</caption><thead><tr><th>위치</th><th>규격</th></tr></thead>"
    + "<tbody><tr><td>메인 롤 후프</td><td>25 mm × 1.8 mm</td></tr></tbody></table>"
    + '<figure id="fig-x"><img src="/images/x.png"/><figcaption>그림 1: 흡기 구성</figcaption></figure>'
    + _h(4, "t-1-1-2", "T 1.1.2")
    + '<blockquote data-chip-quote="2028년 도입"><p>흡기 부품은 표면 영역 안에 있어야 한다.</p>'
    + f"<p>둘째 문단이다. {CHIP.format('2028년 도입')}</p></blockquote>"
    + _h(4, "t-1-1-3", "T 1.1.3")
    + '<span class="katex-display"><span class="katex"><span class="katex-mathml"><math><semantics><mrow>'
    + "<mtext>에너지(J)</mtext><mo>=</mo><mtext>전압(V)</mtext><mo>×</mo><mn>3600</mn></mrow>"
    + '<annotation encoding="application/x-tex">\\text{에너지(J)}</annotation></semantics></math></span>'
    + '<span class="katex-html">에너지(J)=전압(V)×3600</span></span></span>'
    + _h(3, "t-1-2", "T 1.2 긴 절")
    + _h(4, "t-1-2-1", "T 1.2.1")
    + "".join(f"<p>{i}번째 긴 문단은 같은 내용을 여러 번 되풀이해 토큰 상한을 넘기게 만든다.</p>" for i in range(40)),
)

APPENDIX_1 = _page(
    "부록 1 약어",
    _h(1, "appendix", "부록")
    + _h(2, "appendix-1", "부록 1 약어")
    + "<table><thead><tr><th>약어</th><th>뜻</th></tr></thead><tbody>"
    + "".join(f"<tr><td>AB{i}</td><td>약어 {i}번의 영문과 한국어 풀이</td></tr>" for i in range(120))
    + "</tbody></table>",
)

INDEX = "<html><head><title>2027 Formula Student Korea 규정</title></head><body></body></html>"


def _write_build(path, pages):
    path.mkdir()
    (path / "index.html").write_text(INDEX, encoding="utf-8")
    for name, html in pages.items():
        (path / name).write_text(html, encoding="utf-8")
    return path


@pytest.fixture()
def chunks(tmp_path):
    web = _write_build(tmp_path / "web", {"a-1.html": A_1, "t-1.html": T_1, "appendix-1.html": APPENDIX_1})
    out = tmp_path / "chunks.json"
    result = chunk_fsk_rules(web, out, tag="2027-preview-1", source_url="https://example.test/rules.pdf")
    assert json.loads(out.read_text(encoding="utf-8")) == result
    return result


def _section(chunks, post_id):
    return [c for c in chunks if c["post_id"] == post_id]


def test_clauses_keep_their_numbers_under_a_context_header(chunks):
    (first,) = _section(chunks, "fsk-rules-2027-a-1-1")

    assert first["text"].splitlines()[0] == "[2027 Formula Student Korea 규정] A 운영 규정 > A 1 대회 개요 > A 1.1 대회 목적"
    assert "A 1.1.1 본 대회는 대학생 팀이 경쟁하도록 하는 것을 목적으로 한다." in first["text"]
    assert "A 1.1.2 대회는 다음 등급으로 구분된다." in first["text"]
    assert first["chapter_num"] == "A 1" and first["chapter"] == "대회 개요"
    assert first["section_num"] == "A 1.1" and first["section"] == "대회 목적"
    assert first["year"] == "2027" and first["source_version"] == "2027-preview-1"
    assert first["source_type"] == "rules" and first["competition"] == "formula"
    assert first["source_url"] == "https://example.test/rules.pdf"


def test_chips_keep_brackets_and_nested_lists_are_indented(chunks):
    (first,) = _section(chunks, "fsk-rules-2027-a-1-1")

    assert "- [CF] 엔진 시동\n  - 하위 항목\n- 전기포뮬러(EF)" in first["text"]


def test_the_whole_rulebook_is_one_collection_per_year(chunks):
    assert collection_name("2027") == "ksae-rules-formula-2027-v2"
    assert {c["year"] for c in chunks} == {"2027"}
    assert all("document_type" not in c and "collection_key" not in c for c in chunks)


def test_tables_figures_and_math_become_text(chunks):
    (section,) = _section(chunks, "fsk-rules-2027-t-1-1")
    text = section["text"]

    assert "T 1.1.1 표 1: 튜브 규격\n위치 | 규격\n메인 롤 후프 | 25 mm × 1.8 mm" in text
    assert "[그림 1: 흡기 구성]" in text
    assert "T 1.1.3 에너지(J) = 전압(V) × 3600" in text
    assert "\\text" not in text


def test_every_line_of_a_later_year_quote_is_marked_once(chunks):
    (section,) = _section(chunks, "fsk-rules-2027-t-1-1")

    assert "T 1.1.2 [2028년 도입] 흡기 부품은 표면 영역 안에 있어야 한다." in section["text"]
    assert "[2028년 도입] 둘째 문단이다." in section["text"]
    assert section["text"].count("2028년 도입") == 2


def test_long_clause_is_split_within_the_budget_and_continues_by_number(chunks):
    parts = _section(chunks, "fsk-rules-2027-t-1-2")

    assert len(parts) > 1
    assert [c["chunk_index"] for c in parts] == list(range(len(parts)))
    assert all(_token_count(c["text"]) <= MAX_TOKENS for c in chunks)
    assert all(c["text"].splitlines()[1] == "T 1.2.1 (이어짐)" for c in parts[1:])
    body = "\n".join(line for c in parts for line in c["text"].splitlines()[1:])
    for i in range(40):
        assert f"{i}번째 긴 문단" in body


def test_content_without_a_section_belongs_to_the_chapter_and_repeats_the_table_header(chunks):
    parts = _section(chunks, "fsk-rules-2027-appendix-1")

    assert len(parts) > 1
    assert parts[0]["section_num"] == "" and parts[0]["chapter_num"] == "부록 1"
    assert all(c["text"].splitlines()[:2] == ["[2027 Formula Student Korea 규정] 부록 > 부록 1 약어", "약어 | 뜻"] for c in parts)
    rows = [line for c in parts for line in c["text"].splitlines()[2:]]
    assert rows == [f"AB{i} | 약어 {i}번의 영문과 한국어 풀이" for i in range(120)]


def test_tag_year_must_match_the_document(tmp_path):
    web = _write_build(tmp_path / "web", {"a-1.html": A_1})

    with pytest.raises(ValueError, match="2028"):
        chunk_fsk_rules(web, tmp_path / "out.json", tag="2028-v1")
