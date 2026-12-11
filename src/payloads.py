"""Qdrant payload schemas, one per search source.

These are the contract between the ingestion pipeline (``src/*_chunker.py`` ->
``src/uploader.py``) and retrieval (``src/chat.py``, ``mcp_server.py``).
Declaring them here keeps the schema next to the code instead of only in prose.

Discrimination order matters at retrieval time: the knowledge base and rules
payloads carry ``source_type``, and the Q&A payload has none, so ``source_type``
must be checked *before* falling back to ``title`` for Q&A.
"""

from __future__ import annotations

import uuid
from typing import Literal, NotRequired, TypedDict

Confidence = Literal["합의됨", "다수의견", "단일제보", "미해결"]


def point_id(source_id: str | int, chunk_index: int) -> str:
    """Qdrant point id of one chunk, as ``src/uploader.py`` writes it.

    Retrieval uses it to fetch a sibling chunk directly, e.g. the first chunk
    of a Q&A post to learn whether the post has an answer.
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{source_id}_{chunk_index}"))


class BasePayload(TypedDict):
    """Fields every collection carries."""

    id: str | int          # source-level id; chunks of one item share it
    content: str           # embedded text
    chunk_index: int


class QnaPayload(BasePayload):
    """``ksae-qna`` — crawled Q&A board posts. Discriminated by ``title``."""

    category: str          # "Formula" | "Baja" | "EV" (keyword index)
    title: str
    author: str
    date: str
    url: str
    # Added to the chunker on 2026-08-10.  The live collection was uploaded
    # before that and has no point with this field (checked 2026-12-11).
    has_answer: NotRequired[bool]


class RulesPayload(BasePayload):
    """``ksae-rules-*`` — competition rulebooks. Discriminated by ``source_type == "rules"``.

    J_rule PDFs: one collection per competition × document type × year
    (``src/rules_registry.py``), fields ``RULES_2026_PAYLOAD_FIELDS`` in ``main.py``.
    fsk-rules rulebook: one collection per year (``src/fsk_rules_chunker.py``),
    fields ``RULES_FSK_PAYLOAD_FIELDS``; it is one document, so it has no
    ``document_type``, and no J_rule post.
    """

    source_type: Literal["rules"]
    source_version: str
    source_post_id: NotRequired[str]    # KSAE J_rule post number
    source_key: str
    source_file: str
    source_filename: NotRequired[str]
    source_url: str
    source_title: str
    competition: str                    # rules_registry.COMPETITION_KEYS
    document_type: NotRequired[str]     # rules_registry.DOCUMENT_TYPES
    year: str
    chapter: str
    chapter_num: int | str
    section: str
    section_num: int | str


class KbPayload(BasePayload):
    """``ksae-aark-kb`` — AARK community knowledge base.

    Discriminated by ``source_type == "aark"``, which must be tested before
    ``chapter``. There is no ``url``: the source is an anonymous chat log, so
    ``dates`` is the only handle a reader has to cross-check a claim.
    """

    source_type: Literal["aark"]
    source_version: str    # "YYYY-MM-DD+<sha256[:12]>" of the source document
    chapter_num: int
    chapter: str
    section: str
    topic: str
    confidence: Confidence | Literal[""]   # "" for table/brief/note chunks
    dates: list[str]
    kind: Literal["topic", "table", "brief", "note"]
