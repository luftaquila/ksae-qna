"""Chunker for the Formula Student Korea rulebook from luftaquila/fsk-rules.

The rulebook source (``rules.md``) refers to clauses by label (``\\ref{…}``),
and only the fsk-rules build turns labels into clause numbers such as
``T 3.2.1``. So this reads the web build (``node tools/web.ts <dir>``), whose
pages carry the resolved numbers, rather than the Markdown.

The rulebook is one document, so it goes to one collection per year
(``collection_name``). One chunk group per ``h3`` section (or per ``h2``
chapter for content that has no section, such as the abbreviation table).
Clauses (``h4``) are packed into chunks of at most ``MAX_TOKENS`` and split
only when one clause alone is over the budget. Every chunk starts with the
document > part > chapter > section path so that it reads on its own after
retrieval.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup, NavigableString, Tag

from src.chunker import MAX_TOKENS, _split_into_segments, _token_count, _tokenizer
from src.rules_registry import RULES_COLLECTION_PREFIX, RULES_COLLECTION_SUFFIX

logger = logging.getLogger(__name__)

SOURCE_TYPE = "rules"
COMPETITION = "formula"


_PAGE_RE = re.compile(r"^(?P<part>[a-z]+)-(?P<n>\d+)\.html$")
_NUMBERED_RE = re.compile(r"^(?P<num>\S+ [\d.]+)\s*(?P<title>.*)$")
_YEAR_RE = re.compile(r"^(\d{4})")
_WS_RE = re.compile(r"\s+")
_LIST_ITEM_RE = re.compile(r"^\s*(?:-|\d+\.)\s")


@dataclass
class _Line:
    text: str
    # Caption and header rows of the table this row belongs to, repeated at
    # the top of a chunk that starts in the middle of the table.
    carry: tuple[str, ...] = ()


@dataclass
class _Clause:
    number: str
    lines: list[_Line] = field(default_factory=list)


@dataclass
class _Section:
    section_id: str
    part: str
    chapter_num: str
    chapter: str
    section_num: str = ""
    section: str = ""
    clauses: list[_Clause] = field(default_factory=list)


def _heading_text(tag: Tag) -> str:
    return _WS_RE.sub(" ", tag.get_text().replace("​", "")).strip()


def _split_number(text: str) -> tuple[str, str]:
    match = _NUMBERED_RE.match(text)
    if not match:
        raise ValueError(f"번호 없는 제목: {text}")
    return match["num"], match["title"]


def _math_text(math: Tag) -> str:
    """Readable text of a KaTeX span: the MathML leaves, not the TeX source."""
    mathml = math.find("math")
    if mathml is None:
        return math.get_text()
    leaves = [
        leaf.get_text()
        for leaf in mathml.find_all(["mi", "mn", "mo", "mtext"])
        if leaf.find_parent("annotation") is None
    ]
    return " ".join(leaves)


def _inline_text(tag: Tag, drop_chip: str | None = None) -> str:
    """Plain text of an inline run. Chips keep their brackets: ``[EF]``."""
    tag = copy.copy(tag)
    for math in tag.select(".katex"):
        math.replace_with(NavigableString(_math_text(math)))
    for chip in tag.select("[data-document-chip]"):
        text = _WS_RE.sub(" ", chip.get_text()).strip()
        chip.replace_with(NavigableString("" if text == drop_chip else f"[{text}]"))
    for nested in tag.find_all(["ul", "ol"]):
        nested.extract()
    return _WS_RE.sub(" ", tag.get_text()).strip()


def _list_lines(tag: Tag, drop_chip: str | None = None, depth: int = 0) -> list[_Line]:
    lines: list[_Line] = []
    ordered = tag.name == "ol"
    for i, item in enumerate(tag.find_all("li", recursive=False), 1):
        marker = f"{i}." if ordered else "-"
        text = _inline_text(item, drop_chip)
        if text:
            lines.append(_Line(f"{'  ' * depth}{marker} {text}"))
        for nested in item.find_all(["ul", "ol"], recursive=False):
            lines.extend(_list_lines(nested, drop_chip, depth + 1))
    return lines


def _table_lines(table: Tag) -> list[_Line]:
    caption = table.find("caption")
    head: list[str] = []
    if caption is not None:
        head.append(_inline_text(caption))
    rows = [
        " | ".join(_inline_text(cell) for cell in row.find_all(["th", "td"]))
        for row in table.find_all("tr")
    ]
    header_rows = len(table.select("thead tr")) or 1
    carry = tuple(head + rows[:header_rows])
    lines = [_Line(text) for text in carry]
    lines.extend(_Line(row, carry) for row in rows[header_rows:])
    return lines


def _block_lines(tag: Tag, drop_chip: str | None = None) -> list[_Line]:
    """Render one block element of the rulebook body as text lines."""
    if tag.name == "p":
        text = _inline_text(tag, drop_chip)
        return [_Line(text)] if text else []
    if tag.name in ("ul", "ol"):
        return _list_lines(tag, drop_chip)
    if tag.name == "table":
        return _table_lines(tag)
    if tag.name == "figure":
        caption = tag.find("figcaption")
        return [_Line(f"[{_inline_text(caption)}]")] if caption else []
    if tag.name == "blockquote":
        # A quote marks a requirement introduced in a later year (``2028년 도입``).
        # Every line gets the mark, so a chunk that starts or ends inside the
        # quote still says the lines are not in force yet.
        quote = tag.get("data-chip-quote")
        lines: list[_Line] = []
        for child in tag.children:
            if isinstance(child, Tag):
                lines.extend(_block_lines(child, quote))
        if quote:
            lines = [
                _Line(f"[{quote}] {line.text}", tuple(f"[{quote}] {c}" for c in line.carry))
                for line in lines
            ]
        return lines
    if tag.name == "span" and "katex-display" in (tag.get("class") or []):
        return [_Line(_math_text(tag))]
    raise ValueError(f"처리하지 않는 본문 요소: <{tag.name}>")


def _page_order(path: Path) -> tuple[str, int]:
    match = _PAGE_RE.match(path.name)
    assert match
    return match["part"], int(match["n"])


def _read_sections(web_dir: Path) -> tuple[list[_Section], str]:
    """Parse every rule page into sections; return them with a content hash."""
    pages = sorted((p for p in web_dir.glob("*.html") if _PAGE_RE.match(p.name)), key=_page_order)
    if not pages:
        raise FileNotFoundError(f"{web_dir}에 규정 페이지가 없습니다 (node tools/web.ts 결과 폴더인지 확인)")

    digest = hashlib.sha256()
    parts: dict[str, str] = {}
    sections: list[_Section] = []
    current: _Section | None = None
    clause: _Clause | None = None
    chapter: tuple[str, str, str] | None = None  # (h2 id, number, title)

    for page in pages:
        soup = BeautifulSoup(page.read_text(encoding="utf-8"), "html.parser")
        body = soup.select_one("div.document-content")
        if body is None:
            raise ValueError(f"{page.name}에 div.document-content가 없습니다")
        digest.update(str(body).encode("utf-8"))

        for child in body.children:
            if not isinstance(child, Tag):
                continue
            if child.name == "h1":
                parts[child["id"]] = _heading_text(child)
                continue
            if child.name == "h2":
                number, title = _split_number(_heading_text(child))
                chapter = (child["id"], number, title)
                current = clause = None
                continue
            if chapter is None:
                raise ValueError(f"{page.name}: 장(h2) 앞에 본문이 있습니다")
            part = parts[chapter[0].rsplit("-", 1)[0]]
            if child.name == "h3":
                number, title = _split_number(_heading_text(child))
                current = _Section(
                    section_id=child["id"],
                    part=part,
                    chapter_num=chapter[1],
                    chapter=chapter[2],
                    section_num=number,
                    section=title,
                )
                sections.append(current)
                clause = None
                continue
            if current is None:
                # Content that belongs to the chapter itself, with no section.
                current = _Section(
                    section_id=chapter[0],
                    part=part,
                    chapter_num=chapter[1],
                    chapter=chapter[2],
                )
                sections.append(current)
            if child.name == "h4":
                clause = _Clause(_heading_text(child))
                current.clauses.append(clause)
                continue
            if clause is None:
                clause = _Clause("")
                current.clauses.append(clause)
            clause.lines.extend(_block_lines(child))

    return sections, digest.hexdigest()


def _fit_to_budget(text: str, budget: int) -> list[str]:
    if _token_count(text) <= budget:
        return [text]
    ids = _tokenizer.encode(text, add_special_tokens=False)
    return [
        _tokenizer.decode(ids[i : i + budget], skip_special_tokens=True)
        for i in range(0, len(ids), budget)
    ]


def _clause_segments(clause: _Clause, budget: int) -> list[_Line]:
    """Lines of a clause, the first one led by the clause number."""
    lines = list(clause.lines)
    if clause.number:
        if lines and not _LIST_ITEM_RE.match(lines[0].text):
            lines[0] = _Line(f"{clause.number} {lines[0].text}")
        else:
            lines.insert(0, _Line(clause.number))
    segments: list[_Line] = []
    for line in lines:
        if _token_count(line.text) <= budget:
            segments.append(line)
            continue
        for piece in _split_into_segments(line.text):
            segments.extend(_Line(text, line.carry) for text in _fit_to_budget(piece, budget))
    return segments


def _section_chunks(section: _Section, header: str) -> list[str]:
    """Pack whole clauses into chunks; split a clause only when it alone is too long."""
    budget = MAX_TOKENS - _token_count(header) - 4
    chunks: list[str] = []
    buf: list[str] = []
    count = 0

    def flush() -> None:
        nonlocal buf, count
        if buf:
            chunks.append("\n".join([header, *buf]))
        buf, count = [], 0

    for clause in section.clauses:
        segments = _clause_segments(clause, budget)
        clause_tokens = sum(_token_count(s.text) for s in segments)
        if buf and count + clause_tokens > budget:
            flush()
        for i, segment in enumerate(segments):
            tokens = _token_count(segment.text)
            if buf and count + tokens > budget:
                flush()
                lead = []
                if clause.number and i > 0:
                    lead.append(f"{clause.number} (이어짐)")
                if segment.carry and segment.text not in segment.carry:
                    lead.extend(segment.carry)
                buf = lead
                count = sum(_token_count(text) for text in lead)
            buf.append(segment.text)
            count += tokens
    flush()
    return chunks


def collection_name(year: str) -> str:
    """Qdrant collection of one year's rulebook, e.g. ``ksae-rules-formula-2027-v2``."""
    return f"{RULES_COLLECTION_PREFIX}-{COMPETITION}-{year}-{RULES_COLLECTION_SUFFIX}"


def chunk_fsk_rules(
    web_dir: str | Path,
    output_path: str | Path,
    tag: str,
    source_url: str = "",
) -> list[dict[str, Any]]:
    """Chunk an fsk-rules web build into rules chunks.

    Args:
        web_dir: Output folder of ``node tools/web.ts <dir>`` in fsk-rules.
        output_path: Where to write the chunks JSON.
        tag: fsk-rules release tag the build was made from (``2027-preview-1``).
            Its leading year is the rulebook year.
        source_url: Link stored with every chunk, e.g. the release PDF.
    """
    web_dir = Path(web_dir)
    output_path = Path(output_path)

    year_match = _YEAR_RE.match(tag)
    if not year_match:
        raise ValueError(f"태그가 연도로 시작하지 않습니다: {tag}")
    year = year_match.group(1)

    index = BeautifulSoup((web_dir / "index.html").read_text(encoding="utf-8"), "html.parser")
    title = _WS_RE.sub(" ", index.title.get_text()).strip() if index.title else ""
    if not title.startswith(f"{year} "):
        raise ValueError(f"태그 연도 {year}와 문서 제목이 다릅니다: {title!r}")

    sections, source_key = _read_sections(web_dir)

    chunks: list[dict[str, Any]] = []
    for section in sections:
        path = [section.part, f"{section.chapter_num} {section.chapter}"]
        if section.section_num:
            path.append(f"{section.section_num} {section.section}")
        header = f"[{title}] " + " > ".join(path)
        for index_in_section, text in enumerate(_section_chunks(section, header)):
            chunks.append(
                {
                    "post_id": f"fsk-rules-{year}-{section.section_id}",
                    "chunk_index": index_in_section,
                    "text": text,
                    "source_type": SOURCE_TYPE,
                    "source_version": tag,
                    "source_key": source_key,
                    "source_file": str(web_dir),
                    "source_url": source_url,
                    "source_title": title,
                    "competition": COMPETITION,
                    "year": year,
                    "chapter": section.chapter,
                    "chapter_num": section.chapter_num,
                    "section": section.section,
                    "section_num": section.section_num,
                }
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(chunks, f, ensure_ascii=False, indent=2)

    lengths = [_token_count(c["text"]) for c in chunks]
    logger.info("fsk-rules chunking complete: %d sections -> %d chunks", len(sections), len(chunks))
    print(f"Source: {title} ({tag}, {source_key[:12]})")
    print(f"Sections: {len(sections)}, clauses: {sum(len(s.clauses) for s in sections)}")
    print(f"Total chunks: {len(chunks)}")
    if lengths:
        print(f"Token length avg {sum(lengths) / len(lengths):.1f}, min {min(lengths)}, max {max(lengths)}")
    return chunks
