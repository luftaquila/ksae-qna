"""검색 데이터 최신성: 컬렉션 포인트 수와 가장 최근 Q&A 게시일."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src import chat


class FakeQdrant:
    def __init__(self, names, pages, points=None):
        self.names = names
        self.pages = pages
        self.points = points or {}
        self.scrolls = 0

    def get_collections(self):
        return SimpleNamespace(collections=[SimpleNamespace(name=n) for n in self.names])

    def get_collection(self, name):
        return SimpleNamespace(points_count=self.points.get(name, 0))

    def scroll(self, *, collection_name, limit, offset, with_payload, with_vectors):
        assert with_payload == ["date"] and with_vectors is False
        index = offset or 0
        self.scrolls += 1
        next_offset = index + 1 if index + 1 < len(self.pages) else None
        return [SimpleNamespace(payload={"date": d}) for d in self.pages[index]], next_offset


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setattr(chat, "_freshness_cache", None)


def test_freshness_reports_points_and_the_newest_post_across_pages(monkeypatch):
    qna, kb = chat.COLLECTIONS["qna"], chat.COLLECTIONS["kb"]
    fake = FakeQdrant(
        [qna, kb],
        [["2026-03-11", "2025-12-01"], ["2026.11.2", "", "엉뚱한 값"], ["2026-10-30"]],
        {qna: 1200, kb: 300},
    )
    monkeypatch.setattr(chat, "_qdrant", fake)

    result = chat.get_collection_freshness()

    assert result["qna_latest_date"] == "2026-11-02"
    by_key = {c["key"]: c for c in result["collections"]}
    assert by_key["qna"]["points"] == 1200
    assert by_key["kb"]["points"] == 300
    # 없는 규정 컬렉션은 싣지 않는다.
    assert "rules" not in by_key
    assert fake.scrolls == 3

    # 10분 안에는 다시 훑지 않는다.
    chat.get_collection_freshness()
    assert fake.scrolls == 3


def test_a_missing_qna_collection_is_listed_as_missing(monkeypatch):
    monkeypatch.setattr(chat, "_qdrant", FakeQdrant([chat.COLLECTIONS["kb"]], [[]]))

    result = chat.get_collection_freshness()

    by_key = {c["key"]: c for c in result["collections"]}
    assert by_key["qna"]["missing"] is True and by_key["qna"]["points"] is None
    assert result["qna_latest_date"] is None


def test_no_client_means_unavailable(monkeypatch):
    monkeypatch.setattr(chat, "_qdrant", None)
    assert chat.get_collection_freshness()["available"] is False
