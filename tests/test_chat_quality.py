"""Regression tests for retrieval and model-routing defects seen in production."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from src import chat


# 별칭은 Google 이 옮기면 예고 없이 다른 세대로 갈아탄다. 그래서 버전을 박는다.
# 3.7-flash 와 3.5-flash 는 2026-12 에 각각 3.8-flash, 3.6-flash 로 돌려 답하고 있어서
# 같은 모델을 두 번 시도하던 체인을 3.8 → 3.6 → 3.5-flash-lite 로 바꿨다.  2026-12-12 에
# Gemini 4 Hydrogen 을 맨 앞에, 하루 20회짜리 3 Flash 를 Flash-Lite 앞에 더했다.  2026-12-23 에
# Hydrogen 의 후속인 Gemini Helium 을 맨 앞에 더했다.
def test_the_chain_pins_versions_instead_of_a_moving_alias():
    assert chat.MODEL_CHAIN == (
        "gemini-helium",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-3-flash-preview",
        "gemini-3.5-flash-lite",
    )
    for key in chat.MODEL_CHAIN:
        assert chat.MODEL_CONFIG[key]["model_id"] == key
        assert "latest" not in chat.MODEL_CONFIG[key]["model_id"]

    # Pro 는 이 키에서 무료 티어 한도가 0 이라 라우팅에서 빠졌다.
    assert "gemini-3-pro" not in chat.ROUTING_MODEL_KEYS


def test_chat_routing_and_credit_cost_are_fixed():
    assert chat.PRIMARY_MODEL_KEY == "gemini-helium"
    # 보조 호출은 하루 500회인 Flash-Lite 만 쓴다.  하루 20회짜리는 답변 몫이다.
    assert chat.UTILITY_MODEL_CHAIN == ("gemini-3.5-flash-lite",)
    # Hydrogen 은 thinking_level "minimal" 을 400 으로 거절한다.
    assert chat.MODEL_CONFIG["gemini-4-hydrogen"]["lowest_thinking_level"] == "low"
    assert chat.ROUTING_MODEL_KEYS == chat.MODEL_CHAIN
    # Hydrogen 은 high 로 첫 글자까지 43초가 걸려 45초 기한에 닿아서 low 로 쓴다.
    assert chat.MODEL_CONFIG["gemini-4-hydrogen"]["thinking_level"] == "low"
    # Helium 은 low 와 high 의 채점이 같았고 low 가 첫 글자까지 8초쯤 빨랐다.
    assert chat.MODEL_CONFIG["gemini-helium"]["thinking_level"] == "low"
    assert all(chat.MODEL_CONFIG[key]["thinking_level"] == "high" for key in chat.MODEL_CHAIN[2:])
    assert chat.CHAT_CREDIT_COST == 1
    assert all(chat.get_effective_credits(key) == 1 for key in chat.ROUTING_MODEL_KEYS)


def test_routing_migration_enables_the_whole_chain_once(monkeypatch):
    model_updates = []
    site_updates = []
    monkeypatch.setattr(
        chat,
        "get_model_settings_map",
        lambda: {
            chat.MODEL_CHAIN[0]: {"enabled": True},
            chat.MODEL_CHAIN[1]: {"enabled": False},
        },
    )
    monkeypatch.setattr(chat, "get_site_setting", lambda _key: "")
    monkeypatch.setattr(
        chat,
        "set_model_settings",
        lambda key, enabled, credits: model_updates.append((key, enabled, credits)),
    )
    monkeypatch.setattr(
        chat,
        "set_site_setting",
        lambda key, value: site_updates.append((key, value)),
    )

    chat.init_model_settings()

    assert model_updates == [(key, True, None) for key in chat.MODEL_CHAIN]
    assert site_updates == [("model_routing_version", chat.MODEL_ROUTING_VERSION)]
    assert all(chat._model_enabled[key] for key in chat.ROUTING_MODEL_KEYS)


def test_completed_routing_migration_preserves_admin_model_toggle(monkeypatch):
    monkeypatch.setattr(
        chat,
        "get_model_settings_map",
        lambda: {
            chat.MODEL_CHAIN[0]: {"enabled": True},
            chat.MODEL_CHAIN[1]: {"enabled": False},
        },
    )
    monkeypatch.setattr(
        chat,
        "get_site_setting",
        lambda _key: chat.MODEL_ROUTING_VERSION,
    )
    monkeypatch.setattr(
        chat,
        "set_model_settings",
        lambda *_args: pytest.fail("completed migration must not overwrite model settings"),
    )
    monkeypatch.setattr(
        chat,
        "set_site_setting",
        lambda *_args: pytest.fail("completed migration must not rewrite the marker"),
    )

    chat.init_model_settings()

    assert chat._model_enabled[chat.MODEL_CHAIN[0]] is True
    assert chat._model_enabled[chat.MODEL_CHAIN[1]] is False


def test_competition_router_distinguishes_similar_electric_classes():
    assert chat._detect_competition("스마트 e 모빌리티 제동 규정") == "smart_e_mobility"
    assert chat._detect_competition("E-Formula GLVS 장착 위치") == "e_formula"
    assert chat._detect_competition("포뮬러 검차") == "formula"
    assert chat._detect_competition("전기 배선 굵기는?") is None
    assert chat._detect_category("전기차 축전지") == "EV"


def test_explicitly_conflicting_competition_source_is_rejected():
    formula_source = {"source": "Formula 규정", "content": "포뮬러 내연기관 차량"}
    generic_source = {"source": "배선 지식", "content": "커넥터 체결 방법"}
    assert chat._source_matches_competition(formula_source, "smart_e_mobility") is False
    assert chat._source_matches_competition(generic_source, "smart_e_mobility") is True


def test_other_competition_is_treated_as_global_rule_source():
    assert chat._source_matches_competition({"competition": "other"}, "formula") is True
    assert chat._source_matches_competition({"competition": "formula"}, "formula") is True
    assert chat._source_matches_competition({"competition": "baja"}, "formula") is False


def test_missing_electric_alias_collections_route_to_active_families():
    active_keys = [
        "rules-formula-vehicle-technical-2026",
        "rules-smart-e-mobility-vehicle-technical-2026",
    ]

    assert chat._effective_rules_competition("e_formula", active_keys) == "formula"
    assert chat._effective_rules_competition("ev", active_keys) == "smart_e_mobility"
    assert chat._effective_rules_competition("baja", active_keys) == "baja"
    assert chat._source_matches_competition(
        {"competition": "formula"},
        "e_formula",
        {"formula"},
    ) is True


def test_active_exact_e_formula_collection_does_not_fall_back():
    active_keys = [
        "rules-formula-vehicle-technical-2026",
        "rules-e-formula-vehicle-technical-2026",
    ]

    assert chat._effective_rules_competition("e_formula", active_keys) == "e_formula"


def test_build_rules_filter_includes_other_competition():
    filters = chat._build_rules_filter("formula", "event-operation")
    assert filters is not None
    competition_condition = next(condition for condition in filters.must or [] if condition.key == "competition")
    document_type_condition = next(condition for condition in filters.must or [] if condition.key == "document_type")
    assert isinstance(competition_condition.match, chat.models.MatchAny)
    assert set(competition_condition.match.any) == {"formula", "other"}
    assert isinstance(document_type_condition.match, chat.models.MatchValue)
    assert document_type_condition.match.value == "event-operation"


def test_build_rules_filter_keeps_other_as_only_competition_value():
    filters = chat._build_rules_filter("other", "vehicle-technical")
    assert filters is not None
    competition_condition = filters.must[0]
    assert isinstance(competition_condition.match, chat.models.MatchValue)
    assert competition_condition.match.value == "other"


def test_master_rules_chip_expands_only_to_available_detail_collections(monkeypatch):
    available_detail = "ksae-rules-formula-event-operation-2026-v2"
    expected_formula_detail = "rules-formula-event-operation-2026"
    expected_hidden_detail = "rules-formula-vehicle-technical-2026"

    class FakeQdrant:
        def get_collections(self):
            return SimpleNamespace(collections=[SimpleNamespace(name=available_detail)])

    original_qdrant = chat._qdrant
    chat._qdrant = FakeQdrant()
    try:
        expanded = chat.expand_collection_keys(["rules"])
    finally:
        chat._qdrant = original_qdrant

    assert "rules" not in expanded
    assert expected_formula_detail in expanded
    assert expected_hidden_detail not in expanded


def test_public_collections_exposes_only_broad_source_groups():
    public = chat.get_public_collections()

    assert [item["key"] for item in public] == ["rules", "qna", "kb"]
    assert [item["description"] for item in public] == [
        "2026 대회 규정 전체 (Formula/Baja/EV)",
        "KSAE Q&A 게시판 질의응답",
        "AARK 익명톡방 (2025년 2월 ~ 2026년 7월)",
    ]
    assert all("filter" not in item for item in public)
    assert all("competition" not in item for item in public)
    assert all("document_type" not in item for item in public)


def test_collection_discovery_failure_exposes_stable_sources_only(monkeypatch):
    class FailingQdrant:
        def get_collections(self):
            raise RuntimeError("qdrant unavailable")

    monkeypatch.setattr(chat, "_qdrant", FailingQdrant())

    public_keys = [item["key"] for item in chat.get_public_collections()]
    assert public_keys == ["rules", "qna", "kb"]
    assert chat.expand_collection_keys(["rules"]) == []


def test_master_rules_search_passes_global_competition_filter_to_other_collection(monkeypatch):
    captured_filters: dict[str, object] = {}
    formula_collection = chat.COLLECTIONS["rules-formula-event-operation-2026"]
    other_collection = chat.COLLECTIONS["rules-other-event-operation-2026"]

    class FakeEmbedding:
        def encode(self, _query):
            return SimpleNamespace(tolist=lambda: [1.0])

    def fake_search(_vector, collection_name, _limit, _min_score, query_filter, *_args):
        captured_filters[collection_name] = query_filter
        return []

    monkeypatch.setattr(chat, "_model", FakeEmbedding())
    monkeypatch.setattr(chat, "_search_collection", fake_search)
    monkeypatch.setattr(
        chat,
        "_get_available_collections",
        lambda: {formula_collection, other_collection},
    )
    chat._search_cache.clear()

    chat.search_with_metadata(
        "formula 경기진행규정",
        collections=["rules"],
        min_per_collection=0,
    )

    other_filter = captured_filters[other_collection]
    competition_condition = next(
        condition for condition in other_filter.must or [] if condition.key == "competition"
    )
    assert isinstance(competition_condition.match, chat.models.MatchAny)
    assert set(competition_condition.match.any) == {"formula", "other"}


def test_standalone_query_is_not_needlessly_rewritten():
    history = [{"role": "user", "content": "이전 질문"}]
    assert chat._should_rewrite_query("포뮬러 GLVS 장착 위치 규정을 알려줘", history) is False
    assert chat._should_rewrite_query("아니, E-Formula 기준이야", history) is True


def test_rule_query_normalizes_workshop_typos_and_spacing():
    normalized = chat._normalize_rule_query("베기 클램프 일반너트 노드 락")

    assert "배기 클램프" in normalized
    assert "일반 너트" in normalized
    assert "노드락" in normalized
    assert "Nord-Lock" in normalized
    assert "풀림 방지" in normalized
    assert chat._normalize_rule_query(normalized) == normalized


def test_nord_lock_query_adds_fastener_search_terms():
    normalized = chat._normalize_rule_query("베기 클램프 노드락 체결")

    assert normalized == "배기 클램프 노드락 체결 Nord-Lock 너트 체결 풀림 방지"
    assert chat._normalize_rule_query(normalized) == normalized


def test_rewrite_must_preserve_concrete_korean_terms():
    original = "배기 클램프 일반너트"

    assert chat._preserves_query_identifiers(original, "KSAE 자작자동차") is False
    assert chat._preserves_query_identifiers(original, "배기 클램프의 일반 너트 체결 규정") is True


def _fake_response(text, finish_reason="STOP"):
    reason = SimpleNamespace(name=finish_reason) if finish_reason else None
    return SimpleNamespace(text=text, candidates=[SimpleNamespace(finish_reason=reason)])


def _fake_gemini(monkeypatch, *responses, calls=None):
    """Async client stub: each generate_content call returns the next response."""
    queue = list(responses)

    class FakeModels:
        @staticmethod
        async def generate_content(**kwargs):
            if calls is not None:
                calls.append(kwargs)
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    monkeypatch.setattr(chat, "_gemini", SimpleNamespace(aio=SimpleNamespace(models=FakeModels())))
    monkeypatch.setattr(chat, "is_model_available", lambda key: True)


def test_bad_rewrite_falls_back_to_previous_user_context(monkeypatch):
    _fake_gemini(monkeypatch, _fake_response("KSAE 자작자동차"))
    history = [
        {"role": "user", "content": "베기 클램프 노드락 체결"},
        {"role": "assistant", "content": "노드락 사용 관련 답변"},
    ]

    rewritten = asyncio.run(chat._rewrite_query("배기 클램프 일반너트", history))

    assert rewritten is not None
    assert "배기 클램프 노드락 체결" in rewritten
    assert "Nord-Lock" in rewritten
    assert "배기 클램프 일반 너트" in rewritten


def test_vehicle_component_routes_to_vehicle_technical_rules(monkeypatch):
    vehicle_key = "rules-formula-vehicle-technical-2026"
    vehicle_collection = chat.COLLECTIONS[vehicle_key]
    captured_filters: dict[str, object] = {}

    class FakeEmbedding:
        def encode(self, _query):
            return SimpleNamespace(tolist=lambda: [1.0])

    def fake_search(_vector, collection_name, _limit, _score, query_filter, *_args):
        captured_filters[collection_name] = query_filter
        return []

    chat._search_cache.clear()
    monkeypatch.setattr(chat, "_model", FakeEmbedding())
    monkeypatch.setattr(chat, "_search_collection", fake_search)
    monkeypatch.setattr(chat, "_get_available_collections", lambda: {vehicle_collection})

    _, metadata = chat.search_with_metadata("안전벨트 브라켓 규정", collections=["rules"])

    assert metadata["query_hints"]["document_type"] == "vehicle-technical"
    assert metadata["query_hints"]["document_type_filter"] == "vehicle-technical"
    detail_filter = captured_filters[vehicle_collection]
    document_condition = next(
        condition for condition in detail_filter.must or [] if condition.key == "document_type"
    )
    assert document_condition.match.value == "vehicle-technical"
    chat._search_cache.clear()


def test_explicit_safety_document_stays_a_soft_hint_when_collection_is_missing():
    vehicle_key = "rules-formula-vehicle-technical-2026"

    assert chat._infer_document_type_from_query("Formula 안전규정") == "safety"
    assert chat._effective_rules_document_type(
        "safety",
        [vehicle_key],
        "formula",
        "Formula 안전규정",
    ) is None


def test_vehicle_terms_do_not_override_explicit_event_document_type():
    assert chat._infer_document_type_from_query("Baja 시트 경기진행규정") == "event-operation"
    assert chat._infer_document_type_from_query("Baja 시트 등받이 지지 규정") == "vehicle-technical"


def test_existing_document_type_collection_keeps_hard_filter(monkeypatch):
    event_key = "rules-formula-event-operation-2026"
    event_collection = chat.COLLECTIONS[event_key]
    captured_filters: dict[str, object] = {}

    class FakeEmbedding:
        def encode(self, _query):
            return SimpleNamespace(tolist=lambda: [1.0])

    def fake_search(_vector, collection_name, _limit, _score, query_filter, *_args):
        captured_filters[collection_name] = query_filter
        return []

    chat._search_cache.clear()
    monkeypatch.setattr(chat, "_model", FakeEmbedding())
    monkeypatch.setattr(chat, "_search_collection", fake_search)
    monkeypatch.setattr(chat, "_get_available_collections", lambda: {event_collection})

    _, metadata = chat.search_with_metadata("포뮬러 경기진행규정", collections=["rules"])

    assert metadata["query_hints"]["document_type_filter"] == "event-operation"
    detail_filter = captured_filters[event_collection]
    document_condition = next(
        condition for condition in detail_filter.must or [] if condition.key == "document_type"
    )
    assert document_condition.match.value == "event-operation"
    chat._search_cache.clear()


def test_candidate_pool_caps_dominant_source_without_guaranteeing_equal_slots():
    sources = []
    for index in range(24):
        sources.append({"collection": "qna", "score": 1.0 - index / 1000})
    for index in range(8):
        sources.append({"collection": "rules-formula-vehicle-technical-2026", "score": 0.8 - index / 1000})
    for index in range(8):
        sources.append({"collection": "kb", "source_type": "aark", "score": 0.7 - index / 1000})

    balanced = chat._balance_candidate_pool(sources, 24)
    counts = chat._candidate_counts(balanced)

    assert counts == {"qna": 12, "rules": 8, "aark": 4, "other": 0}


def test_smart_e_document_type_filter_uses_internal_competition_key():
    event_key = "rules-smart-e-mobility-event-operation-2026"

    assert chat._effective_rules_document_type(
        "event-operation",
        [event_key],
        "smart_e_mobility",
        "스마트 e 모빌리티 경기진행규정",
    ) == "event-operation"


def test_electric_alias_uses_fallback_family_for_document_filter(monkeypatch):
    formula_key = "rules-formula-vehicle-technical-2026"
    smart_e_key = "rules-smart-e-mobility-vehicle-technical-2026"
    available = {chat.COLLECTIONS[formula_key], chat.COLLECTIONS[smart_e_key]}

    class FakeEmbedding:
        def encode(self, _query):
            return SimpleNamespace(tolist=lambda: [1.0])

    def fake_search(*_args, **_kwargs):
        return []

    chat._search_cache.clear()
    monkeypatch.setattr(chat, "_model", FakeEmbedding())
    monkeypatch.setattr(chat, "_search_collection", fake_search)
    monkeypatch.setattr(chat, "_get_available_collections", lambda: available)

    _, e_formula_meta = chat.search_with_metadata("E-Formula GLVS 장착 위치", collections=["rules"])
    _, ev_meta = chat.search_with_metadata("EV 방화벽 규정", collections=["rules"])

    assert e_formula_meta["query_hints"]["competition_filter"] == "formula"
    assert e_formula_meta["query_hints"]["document_type_filter"] == "vehicle-technical"
    assert ev_meta["query_hints"]["competition_filter"] == "smart_e_mobility"
    assert ev_meta["query_hints"]["document_type_filter"] == "vehicle-technical"
    chat._search_cache.clear()


def test_technical_division_rules_route_to_explicit_other_document():
    other_key = "rules-other-other-2026"

    assert chat._infer_document_type_from_query("기술부문규정") == "other"
    assert chat._effective_rules_document_type(
        "other",
        [other_key],
        None,
        "기술부문규정",
    ) == "other"


def test_aark_unresolved_is_searched_but_penalized():
    unresolved = {
        "collection": "kb",
        "source_type": "aark",
        "confidence": "미해결",
        "content": "결론: 답변 없음",
    }
    agreed = {
        "collection": "kb",
        "source_type": "aark",
        "confidence": "합의됨",
        "content": "결론: 사용할 수 있음",
    }

    assert chat._aark_evidence_penalty(unresolved) == 2.0
    assert chat._aark_evidence_penalty(agreed) == 0.0


def test_prompt_separates_rules_when_multiple_competitions_are_returned():
    sources = [
        {"source": "Formula 규정", "url": "", "content": "방화벽", "competition": "formula"},
        {"source": "Baja 규정", "url": "", "content": "방화벽", "competition": "baja"},
    ]

    prompt = chat._build_prompt("방화벽 규정 설명", sources)

    assert "이를 하나의 규정처럼 합치지 말고" in prompt


def test_reranker_excerpt_contains_the_answer_not_only_question():
    content = "[질문] 긴 질문\n조건을 묻습니다.\n\n[답변]\n실제 답변 핵심"
    excerpt = chat._rerank_excerpt({"content": content})
    assert "[답변]" in excerpt
    assert "실제 답변 핵심" in excerpt


def test_question_only_qna_points_are_excluded(monkeypatch):
    points = [
        SimpleNamespace(
            vector=None,
            score=0.95,
            payload={"id": 1, "title": "미답변", "content": "[질문] 허용되나요?"},
        ),
        SimpleNamespace(
            vector=None,
            score=0.90,
            payload={"id": 2, "title": "답변 있음", "content": "[질문] 허용되나요?\n[답변]\n가능합니다."},
        ),
    ]

    class FakeQdrant:
        def query_points(self, **_kwargs):
            return SimpleNamespace(points=points)

    monkeypatch.setattr(chat, "_qdrant", FakeQdrant())
    hits = chat._search_collection(
        [1.0], chat.COLLECTIONS["qna"], 10, 0.0, None
    )
    assert [hit["post_id"] for hit in hits] == [2]


def test_prompt_forbids_unsupported_permission_claims():
    assert "문서에 없는 규정 번호, 수치, 허용 여부를 만들어내지 마세요" in chat.SYSTEM_PROMPT
    prompt = chat._build_prompt("검차에 사용 가능한가요?", [], retrieval_status="ok")
    assert "허용 여부·검차 판단은 단정하지 마세요" in prompt


def test_aark_search_ignores_legacy_confidence_filter(monkeypatch):
    captured_filters = []

    class FakeEmbedding:
        def encode(self, _query):
            return SimpleNamespace(tolist=lambda: [1.0])

    def fake_search(_vector, _collection, _limit, _score, query_filter, *_args):
        captured_filters.append(query_filter)
        return []

    chat._search_cache.clear()
    monkeypatch.setattr(chat, "_model", FakeEmbedding())
    monkeypatch.setattr(chat, "_search_collection", fake_search)

    chat.search_with_metadata(
        "질문",
        collections=["kb"],
        confidence=["합의됨"],
    )

    assert "filter" not in chat.COLLECTION_REGISTRY["kb"]
    assert captured_filters == [None]
    chat._search_cache.clear()


def test_failure_before_the_first_token_steps_down_one_generation(monkeypatch):
    async def no_rewrite(_query, _history):
        return None

    async def no_rerank(_query, sources, _limit, _search_query=None, **_kwargs):
        return sources

    async def fake_stream(_contents, model_key, fallback_from=None, **_kwargs):
        if model_key == chat.MODEL_CHAIN[0]:
            yield f'event: model\ndata: {{"resolved_model":"{model_key}"}}\n\n'
            error = {"provider": "gemini", "code": "rate_limited", "message": "retry in 47s"}
            yield f"event: error\ndata: {json.dumps(error)}\n\n"
            return
        model = {
            "requested_model": fallback_from,
            "resolved_model": model_key,
            "resolved_model_id": model_key,
        }
        yield f"event: model\ndata: {json.dumps(model)}\n\n"
        yield 'event: token\ndata: "대체 응답"\n\n'
        yield f'event: usage\ndata: {{"resolved_model":"{model_key}"}}\n\n'

    monkeypatch.setattr(chat, "_rewrite_query", no_rewrite)
    monkeypatch.setattr(chat, "_rerank_results", no_rerank)
    monkeypatch.setattr(chat, "_stream_gemini", fake_stream)
    monkeypatch.setattr(
        chat,
        "search_with_metadata",
        lambda *_args, **_kwargs: ([], {"status": "ok", "failed_collections": {}}),
    )
    monkeypatch.setattr(chat, "is_model_available", lambda key: key in chat.ROUTING_MODEL_KEYS)

    async def collect():
        return [event async for event in chat.search_and_stream("질문")]

    events = asyncio.run(collect())
    assert any(event.startswith("event: fallback") for event in events)
    assert any("대체 응답" in event for event in events)
    assert not any(event.startswith("event: error") for event in events)


def test_the_next_generation_is_used_directly_when_the_newest_is_unavailable(monkeypatch):
    async def no_rewrite(_query, _history):
        return None

    async def no_rerank(_query, sources, _limit, _search_query=None, **_kwargs):
        return sources

    called = []

    async def fake_stream(_contents, model_key, fallback_from=None, **_kwargs):
        called.append((model_key, fallback_from))
        yield 'event: token\ndata: "대체 응답"\n\n'
        yield f'event: usage\ndata: {{"resolved_model":"{model_key}"}}\n\n'

    monkeypatch.setattr(chat, "_rewrite_query", no_rewrite)
    monkeypatch.setattr(chat, "_rerank_results", no_rerank)
    monkeypatch.setattr(chat, "_stream_gemini", fake_stream)
    monkeypatch.setattr(
        chat,
        "search_with_metadata",
        lambda *_args, **_kwargs: ([], {"status": "ok", "failed_collections": {}}),
    )
    monkeypatch.setattr(chat, "is_model_available", lambda key: key == chat.MODEL_CHAIN[1])

    async def collect():
        return [event async for event in chat.search_and_stream("질문")]

    events = asyncio.run(collect())
    # 유일한 후보라 fallback_from 은 비어 있다 — 그 자리가 곧 체인의 시작이다.
    assert called == [(chat.MODEL_CHAIN[1], None)]
    assert any(event.startswith("event: fallback") for event in events)
    assert any("대체 응답" in event for event in events)


def _routing_harness(monkeypatch, fake_stream, available=None):
    """체인 라우팅만 남기고 검색·재작성·리랭크를 걷어낸다."""
    async def no_rewrite(_query, _history):
        return None

    async def no_rerank(_query, sources, _limit, _search_query=None, **_kwargs):
        return sources

    monkeypatch.setattr(chat, "_rewrite_query", no_rewrite)
    monkeypatch.setattr(chat, "_rerank_results", no_rerank)
    monkeypatch.setattr(chat, "_stream_gemini", fake_stream)
    monkeypatch.setattr(
        chat,
        "search_with_metadata",
        lambda *_args, **_kwargs: ([], {"status": "ok", "failed_collections": {}}),
    )
    monkeypatch.setattr(
        chat,
        "is_model_available",
        lambda key: key in (available if available is not None else chat.MODEL_CHAIN),
    )

    async def collect():
        return [event async for event in chat.search_and_stream("질문")]

    return asyncio.run(collect())


# Pro 로 넘어가던 예전 경로는 무료 티어 한도가 0 이라 한 번도 성공할 수 없었다.
# 같은 계열에서 한 세대씩 내려가면 앞 세대가 분당 한도에 걸려도 답변이 나간다.
def test_the_chain_walks_down_one_generation_at_a_time(monkeypatch):
    called = []

    async def fake_stream(_contents, model_key, fallback_from=None, **_kwargs):
        called.append((model_key, fallback_from))
        if model_key != chat.MODEL_CHAIN[-1]:
            yield 'event: error\ndata: {"provider":"gemini","code":"rate_limited"}\n\n'
            return
        yield 'event: token\ndata: "마지막 세대 응답"\n\n'
        yield f'event: usage\ndata: {{"resolved_model":"{chat.MODEL_CHAIN[-1]}"}}\n\n'

    events = _routing_harness(monkeypatch, fake_stream)

    assert [key for key, _ in called] == list(chat.MODEL_CHAIN)
    # 내려간 횟수만큼 fallback 이벤트가 나간다.
    assert len([e for e in events if e.startswith("event: fallback")]) == len(chat.MODEL_CHAIN) - 1
    # 중간 오류는 사용자에게 나가지 않는다 — 마지막 세대가 답을 냈다.
    assert not any(e.startswith("event: error") for e in events)
    assert any("마지막 세대 응답" in e for e in events)


def test_the_last_generations_error_reaches_the_user(monkeypatch):
    called = []

    async def fake_stream(_contents, model_key, fallback_from=None, **_kwargs):
        called.append(model_key)
        yield 'event: error\ndata: {"provider":"gemini","code":"rate_limited"}\n\n'

    events = _routing_harness(monkeypatch, fake_stream)

    # 전부 시도하고, 마지막 오류는 그대로 전달돼 이용권이 환불된다.
    assert called == list(chat.MODEL_CHAIN)
    assert len([e for e in events if e.startswith("event: error")]) == 1


# 토큰이 한 번 나간 뒤에는 되돌릴 수 없으니 다음 세대로 내려가지 않는다.
def test_a_failure_after_the_first_token_is_not_retried(monkeypatch):
    called = []

    async def fake_stream(_contents, model_key, fallback_from=None, **_kwargs):
        called.append(model_key)
        yield 'event: token\ndata: "앞부분"\n\n'
        yield 'event: error\ndata: {"provider":"gemini","code":"provider_error"}\n\n'

    events = _routing_harness(monkeypatch, fake_stream)

    assert called == [chat.MODEL_CHAIN[0]]
    assert not any(e.startswith("event: fallback") for e in events)
    assert any(e.startswith("event: error") for e in events)


# ---------------------------------------------------------------------------
# 2026-12 answer-reliability changes
# ---------------------------------------------------------------------------


def _available(*collection_keys):
    return {chat.COLLECTIONS[key] for key in collection_keys}


# `rules` 는 칩 키일 뿐 컬렉션이 아니다. 펼치면 Qdrant 에 있는 규정 컬렉션만 남는다.
def test_rules_chip_expands_to_available_rule_collections_only():
    detail_key = "rules-formula-vehicle-technical-2026"
    available = _available("qna", "kb", detail_key)

    assert "rules" not in chat.COLLECTIONS
    assert chat.expand_collection_keys(None, available) == ["qna", "kb", detail_key]
    assert chat.expand_collection_keys(["rules"], available) == [detail_key]


# 문장 전체를 MatchText 에 넣으면 모든 단어가 들어 있는 점만 맞아서 실제 질문 대부분이
# 0건이었다. 부품 번호는 따로 갈래를 만들어야 문장 속에서도 걸린다.
def test_lexical_arm_adds_part_number_tokens_from_a_sentence():
    texts = chat._lexical_match_texts("UL94 V-0 등급 전선도 만족해야 하나요?")

    assert texts[0] == "UL94 V-0 등급 전선도 만족해야 하나요?"
    assert texts[1] == "UL94 V-0"
    assert chat._lexical_match_texts("방화벽 재질") == ["방화벽 재질"]
    assert chat._lexical_match_texts("M8") == ["M8"]


def test_hybrid_search_sends_one_text_arm_per_match_text(monkeypatch):
    captured = {}

    class FakeQdrant:
        def query_points(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(points=[])

    monkeypatch.setattr(chat, "_qdrant", FakeQdrant())
    chat._search_collection(
        [1.0], chat.COLLECTIONS["qna"], 5, 0.0, None, query_text="UL94 V-0 전선 규정"
    )

    prefetch = captured["prefetch"]
    assert len(prefetch) == 3
    assert prefetch[0].filter is None
    match_texts = [p.filter.must[0].match.text for p in prefetch[1:]]
    assert match_texts == ["UL94 V-0 전선 규정", "UL94 V-0"]


def test_qna_hits_carry_the_post_date_into_the_prompt(monkeypatch):
    points = [
        SimpleNamespace(
            vector=None,
            score=0.9,
            payload={
                "id": 7,
                "title": "방화벽 재질",
                "date": "2023-05-02",
                "content": "[질문] 알루미늄 가능?\n[답변]\n가능합니다.",
            },
        )
    ]

    class FakeQdrant:
        def query_points(self, **_kwargs):
            return SimpleNamespace(points=points)

    monkeypatch.setattr(chat, "_qdrant", FakeQdrant())
    hits = chat._search_collection([1.0], chat.COLLECTIONS["qna"], 5, 0.0, None)

    assert hits[0]["date"] == "2023-05-02"
    prompt = chat._build_prompt("방화벽 재질", hits)
    assert "[문서 1] 방화벽 재질 (작성일 2023-05-02)" in prompt
    assert "작성일 당시의 규정" in chat.SYSTEM_PROMPT


# 생각 토큰도 max_output_tokens 에 들어가서 150 토큰 한도에선 재작성이 중간에 잘렸고,
# "User: 바하는? (" 같은 조각이 검색어로 쓰였다.
def test_truncated_rewrite_is_not_used(monkeypatch):
    _fake_gemini(
        monkeypatch,
        _fake_response("바하 방화", finish_reason="MAX_TOKENS"),
        _fake_response("바하 방화", finish_reason="MAX_TOKENS"),
    )
    history = [
        {"role": "user", "content": "포뮬러 방화벽 재질 규정"},
        {"role": "assistant", "content": "포뮬러는 ..."},
    ]

    rewritten = asyncio.run(chat._rewrite_query("바하는?", history))

    assert rewritten == chat._contextual_fallback_query("바하는?", history)


def test_rewrite_that_echoes_a_role_label_is_rejected():
    assert chat._clean_rewrite("User: 바하는? (") is None
    assert chat._clean_rewrite("사용자: 바하는?") is None
    assert chat._clean_rewrite('검색 쿼리: "바하 방화벽 재질 규정"\n') == "바하 방화벽 재질 규정"


def test_rewrite_uses_minimal_thinking_and_a_larger_budget(monkeypatch):
    calls = []
    _fake_gemini(monkeypatch, _fake_response("바하 방화벽 재질 규정"), calls=calls)
    history = [
        {"role": "user", "content": "방화벽 재질 규정"},
        {"role": "assistant", "content": "..."},
    ]

    rewritten = asyncio.run(chat._rewrite_query("바하는?", history))

    assert rewritten == "바하 방화벽 재질 규정"
    config = calls[0]["config"]
    assert config.max_output_tokens == chat.REWRITE_MAX_OUTPUT_TOKENS
    assert config.http_options.timeout == chat.REWRITE_TIMEOUT_S * 1000
    assert calls[0]["model"] == "gemini-3.5-flash-lite"
    assert config.thinking_config.thinking_level.name == "MINIMAL"


def test_minimal_thinking_is_kept_for_models_that_accept_it(monkeypatch):
    # 3.8-flash 는 minimal 을 400 으로 거절해서 그 모델에는 low 를 보낸다.
    monkeypatch.setattr(chat, "UTILITY_MODEL_CHAIN", ("gemini-3.8-flash", "gemini-3.5-flash-lite"))
    calls = []
    _fake_gemini(monkeypatch, RuntimeError("503"), _fake_response("ok"), calls=calls)

    asyncio.run(
        chat._generate_utility(
            "test", "prompt", max_output_tokens=10, thinking_level="minimal", timeout_s=1
        )
    )

    assert calls[1]["model"] == "gemini-3.5-flash-lite"
    assert calls[1]["config"].thinking_config.thinking_level.name == "MINIMAL"


def test_utility_call_moves_to_the_next_model_on_failure(monkeypatch):
    monkeypatch.setattr(chat, "UTILITY_MODEL_CHAIN", ("gemini-3.8-flash", "gemini-3.5-flash-lite"))
    calls = []
    _fake_gemini(
        monkeypatch,
        RuntimeError("503 UNAVAILABLE"),
        _fake_response("ok"),
        calls=calls,
    )

    text = asyncio.run(
        chat._generate_utility(
            "test", "prompt", max_output_tokens=10, thinking_level="low", timeout_s=1
        )
    )

    assert text == "ok"
    assert [call["model"] for call in calls] == [
        chat.MODEL_CONFIG[key]["model_id"] for key in chat.UTILITY_MODEL_CHAIN
    ]


def _sources(n):
    return [
        {"source": f"doc{i}", "content": f"내용 {i}", "url": "", "score": 1 - i / 100, "collection": "qna"}
        for i in range(n)
    ]


def test_rerank_keeps_the_vector_top_when_every_document_scores_low(monkeypatch):
    scores = [{"index": i, "score": 0} for i in range(8)]
    _fake_gemini(monkeypatch, _fake_response(json.dumps(scores)))

    ranked = asyncio.run(chat._rerank_results("질문", _sources(8), 7))

    assert [s["source"] for s in ranked] == ["doc0", "doc1", "doc2", "doc3", "doc4"]
    assert all("rerank_score" in s for s in ranked)


def test_rerank_fills_the_places_after_the_vector_top(monkeypatch):
    # 재순위가 벡터 1위를 낮게 매겨도 남고, 벡터 9위·7위를 높게 매기면 남은 두 자리에 들어간다.
    scores = [{"index": 0, "score": 1}, {"index": 1, "score": 6}, {"index": 2, "score": 5},
              {"index": 3, "score": 4}, {"index": 4, "score": 3}, {"index": 5, "score": 2},
              {"index": 6, "score": 7}, {"index": 7, "score": 0}, {"index": 8, "score": 9}]
    calls = []
    _fake_gemini(monkeypatch, _fake_response(json.dumps(scores)), calls=calls)

    ranked = asyncio.run(
        chat._rerank_results("바하는?", _sources(9), 7, search_query="바하 방화벽 재질 규정")
    )

    assert [s["source"] for s in ranked] == ["doc8", "doc6", "doc1", "doc2", "doc3", "doc4", "doc0"]
    assert "바하 방화벽 재질 규정" in calls[0]["contents"]
    assert calls[0]["config"].max_output_tokens == chat.RERANK_MAX_OUTPUT_TOKENS


def test_rerank_additions_must_pass_the_floor(monkeypatch):
    scores = [{"index": i, "score": 2} for i in range(9)]
    _fake_gemini(monkeypatch, _fake_response(json.dumps(scores)))

    ranked = asyncio.run(chat._rerank_results("질문", _sources(9), 7))

    assert [s["source"] for s in ranked] == ["doc0", "doc1", "doc2", "doc3", "doc4"]


def test_an_unanswered_aark_item_gets_no_fixed_place(monkeypatch):
    sources = _sources(8)
    sources[1] = {**sources[1], "collection": "kb", "source_type": "aark", "confidence": "미해결"}
    scores = [{"index": i, "score": 5} for i in range(8)]
    _fake_gemini(monkeypatch, _fake_response(json.dumps(scores)))

    ranked = asyncio.run(chat._rerank_results("질문", sources, 7))

    # doc1 은 고정 자리를 받지 못하고 감점(5-2=3)으로 남은 자리 경쟁에서 doc6·doc7(5)에 밀린다.
    assert [s["source"] for s in ranked] == ["doc0", "doc2", "doc3", "doc4", "doc5", "doc6", "doc7"]


def test_rerank_failure_keeps_vector_order_without_scores(monkeypatch):
    _fake_gemini(
        monkeypatch,
        _fake_response('[{"index": 0, "sc', finish_reason="MAX_TOKENS"),
        _fake_response('[{"index": 0, "sc', finish_reason="MAX_TOKENS"),
    )

    ranked = asyncio.run(chat._rerank_results("질문", _sources(4), 7))

    assert [s["source"] for s in ranked] == ["doc0", "doc1", "doc2", "doc3"]
    assert not any("rerank_score" in s for s in ranked)


def test_year_comparison_is_judged_by_the_utility_model(monkeypatch):
    calls = []
    _fake_gemini(monkeypatch, _fake_response('{"compares_years": true}'), calls=calls)

    judged = asyncio.run(chat._judge_rule_change("축전지 박스 규정 바뀐 거 있어?", "2027 축전지 박스 규정 변경"))

    assert judged is True
    assert [call["model"] for call in calls] == ["gemini-3.5-flash-lite"]
    assert "질문: 축전지 박스 규정 바뀐 거 있어?" in calls[0]["contents"]
    assert "2027 축전지 박스 규정 변경" in calls[0]["contents"]
    assert calls[0]["config"].response_mime_type == "application/json"


@pytest.mark.parametrize(
    "response",
    ['{"compares_years": false}', '{"compares_years": "true"}', "true", "not json", RuntimeError("503")],
)
def test_year_comparison_is_false_unless_the_model_says_true(monkeypatch, response):
    _fake_gemini(monkeypatch, response if isinstance(response, Exception) else _fake_response(response))

    assert asyncio.run(chat._judge_rule_change("2026 대회에서 설계 변경하면 재검차 받아야 하나요?")) is False


def _year_stream(monkeypatch, hits, verdict):
    seen = {"judged": [], "rerank": [], "expanded": 0, "prompt": None}

    async def no_rewrite(_query, _history):
        return None

    async def judge(query, search_query=None):
        seen["judged"].append(query)
        return verdict

    async def capture_rerank(_query, sources, _limit, _search_query=None, compare_rule_years=False):
        seen["rerank"].append(compare_rule_years)
        return sources

    def expand(sources):
        seen["expanded"] += 1
        return sources

    async def fake_stream(contents, model_key, fallback_from=None, **_kwargs):
        seen["prompt"] = contents[-1].parts[0].text
        yield 'event: token\ndata: "답"\n\n'
        yield f'event: usage\ndata: {{"resolved_model":"{model_key}"}}\n\n'

    monkeypatch.setattr(chat, "_rewrite_query", no_rewrite)
    monkeypatch.setattr(chat, "_judge_rule_change", judge)
    monkeypatch.setattr(chat, "_rerank_results", capture_rerank)
    monkeypatch.setattr(chat, "_expand_rule_chapters", expand)
    monkeypatch.setattr(chat, "_stream_gemini", fake_stream)
    monkeypatch.setattr(
        chat, "search_with_metadata", lambda *_a, **_k: (list(hits), {"status": "ok", "failed_collections": {}})
    )
    monkeypatch.setattr(chat, "is_model_available", lambda key: True)

    async def run():
        return [e async for e in chat.search_and_stream("2027년에 달라진 축전지 박스 규정")]

    return seen, asyncio.run(run())


def test_year_comparison_drives_rerank_expansion_and_prompt(monkeypatch):
    hits = [_rule("2027 EF 5.5", "2027", "ef-5-5"), _rule("2026 제65조", "2026", "s65")]

    seen, events = _year_stream(monkeypatch, hits, True)

    assert seen["judged"] == ["2027년에 달라진 축전지 박스 규정"]
    assert seen["rerank"] == [True]
    assert seen["expanded"] == 1
    assert "연도에 따라 달라진 점을 묻는 질문" in seen["prompt"]
    assert _event(events, "retrieval")[0]["compare_rule_years"] is True


def test_a_question_judged_not_to_compare_years_is_answered_the_usual_way(monkeypatch):
    hits = [_rule("2027 EF 5.5", "2027", "ef-5-5"), _rule("2026 제65조", "2026", "s65")]

    seen, _events = _year_stream(monkeypatch, hits, False)

    assert seen["rerank"] == [False]
    assert seen["expanded"] == 0
    assert "연도에 따라 달라진 점을 묻는 질문" not in seen["prompt"]


def test_year_comparison_is_not_asked_when_candidates_hold_one_year(monkeypatch):
    hits = [_rule("2026 제65조", "2026", "s65"), _rule("2026 제64조", "2026", "s64")]

    seen, _events = _year_stream(monkeypatch, hits, True)

    assert seen["judged"] == []
    assert seen["rerank"] == [False]
    assert seen["expanded"] == 0


def _rule(name, year, post_id, score=0.5, collection=None):
    return {
        "source": name,
        "content": f"{name} 본문",
        "url": "",
        "score": score,
        "collection": collection or f"rules-{year}",
        "source_type": "rules",
        "year": year,
        "post_id": post_id,
    }


def test_rule_change_rerank_keeps_the_other_year(monkeypatch):
    sources = [
        _rule("2027 EF 5.5", "2027", "ef-5-5"),
        _rule("2027 EF 5.2", "2027", "ef-5-2"),
        _rule("2027 T 3.7", "2027", "t-3-7"),
        _rule("2026 제67조", "2026", "s67"),
        _rule("2026 제65조", "2026", "s65"),
    ]
    scores = [{"index": 0, "score": 9}, {"index": 1, "score": 6}, {"index": 2, "score": 5},
              {"index": 3, "score": 1}, {"index": 4, "score": 2}]
    calls = []
    _fake_gemini(monkeypatch, _fake_response(json.dumps(scores)), calls=calls)

    ranked = asyncio.run(
        chat._rerank_results("2027년에 달라진 축전지 박스 규정", sources, 3, compare_rule_years=True)
    )

    # 2026 조항이 모두 하한 아래여도 재순위가 가장 높게 매긴 2026 조항 하나는 남는다.
    assert [s["source"] for s in ranked] == ["2027 EF 5.5", "2027 EF 5.2", "2026 제65조"]
    assert "다른 연도의 규정 조항도" in calls[0]["contents"]


def test_rerank_without_year_comparison_drops_low_scores(monkeypatch):
    sources = [_rule("2027 EF 5.5", "2027", "ef-5-5"), _rule("2026 제65조", "2026", "s65")]
    calls = []
    _fake_gemini(
        monkeypatch, _fake_response(json.dumps([{"index": 0, "score": 9}, {"index": 1, "score": 1}])), calls=calls
    )

    ranked = asyncio.run(chat._rerank_results("축전지 박스 규정", sources, 1))

    assert [s["source"] for s in ranked] == ["2027 EF 5.5"]
    assert "다른 연도의 규정 조항도" not in calls[0]["contents"]


def test_section_chunks_are_joined_without_repeated_headings():
    joined = chat._join_section_chunks([
        "[제12장] 축전지\n[제65조] 축전지 박스\n① 첫 항",
        "[제12장] 축전지\n[제65조] 축전지 박스\n② 둘째 항",
    ])

    assert joined == "[제12장] 축전지\n[제65조] 축전지 박스\n① 첫 항\n② 둘째 항"


class _SectionQdrant:
    def __init__(self, sections):
        self.by_id = {
            chat.point_id(post_id, index): {"chunk_index": index, "content": content}
            for post_id, chunks in sections.items()
            for index, content in enumerate(chunks)
        }
        self.calls = []

    def retrieve(self, collection_name, ids, with_payload, with_vectors):
        self.calls.append(collection_name)
        # 순서를 뒤집어 돌려줘도 chunk_index 순서로 합쳐야 한다.
        return [SimpleNamespace(payload=self.by_id[i]) for i in reversed(ids) if i in self.by_id]


class _FakeEncoder:
    def __init__(self):
        self.texts = []

    def encode(self, text):
        self.texts.append(text)
        return SimpleNamespace(tolist=lambda: [0.1, 0.2])


def test_rule_change_expands_the_anchor_and_its_counterpart_in_the_other_year(monkeypatch):
    qdrant = _SectionQdrant({
        "ef-5-5": ["[2027] EF 5.5\nEF 5.5.1 섀시 내부", "[2027] EF 5.5\nEF 5.5.5 강철 1.25 mm"],
        "s65": ["[제65조]\n① 프레임 내부", "[제65조]\n⑤ 철판 2mm"],
    })
    monkeypatch.setattr(chat, "_qdrant", qdrant)
    encoder = _FakeEncoder()
    monkeypatch.setattr(chat, "_model", encoder)
    searched = []

    def fake_search(vector, col_name, limit, min_score, qf):
        searched.append(col_name)
        return [_rule("2026 제65조", "2026", "s65", score=0.8, collection="rules-2026")]

    monkeypatch.setattr(chat, "_search_collection", fake_search)
    qna = {"source": "Q&A", "content": "[답변] 예", "url": "", "score": 0.4, "collection": "qna", "post_id": 1}
    sources = [
        _rule("2027 EF 5.5", "2027", "ef-5-5"),
        qna,
        _rule("2027 EF 5.5", "2027", "ef-5-5"),
        _rule("2027 T 3.7", "2027", "t-3-7"),
        # 재순위가 남긴 2026 조각은 정비·충전 조항이다.  기준 절과 가까운 축전지 박스 절로 바뀐다.
        _rule("2026 제67조", "2026", "s67"),
    ]

    expanded = chat._expand_rule_chapters(sources)

    assert [s["post_id"] for s in expanded] == ["ef-5-5", 1, "t-3-7", "s65"]
    assert expanded[0]["content"] == "[2027] EF 5.5\nEF 5.5.1 섀시 내부\nEF 5.5.5 강철 1.25 mm"
    assert expanded[3]["content"] == "[제65조]\n① 프레임 내부\n⑤ 철판 2mm"
    assert expanded[2]["content"] == "2027 T 3.7 본문"
    assert expanded[1] is qna
    # 짝은 기준 조각 하나가 아니라 기준 절 전체로 찾는다.
    assert encoder.texts == ["[2027] EF 5.5\nEF 5.5.1 섀시 내부\nEF 5.5.5 강철 1.25 mm"]
    assert searched == ["rules-2026"]


def test_rule_change_keeps_the_reranked_section_when_the_counterpart_search_fails(monkeypatch):
    monkeypatch.setattr(chat, "_qdrant", _SectionQdrant({"ef-5-5": ["EF 5.5.1"], "s67": ["제67조 ①"]}))
    monkeypatch.setattr(chat, "_model", _FakeEncoder())

    def failing_search(*_args, **_kwargs):
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(chat, "_search_collection", failing_search)
    sources = [_rule("2027 EF 5.5", "2027", "ef-5-5"), _rule("2026 제67조", "2026", "s67")]

    expanded = chat._expand_rule_chapters(sources)

    assert [s["content"] for s in expanded] == ["EF 5.5.1", "제67조 ①"]


def test_rule_change_anchor_is_the_section_with_the_most_rerank_score(monkeypatch):
    monkeypatch.setattr(chat, "_qdrant", _SectionQdrant({
        "cf-5-2": ["CF 5.2.1 HSC"], "ef-5-5": ["EF 5.5.1 TSAC", "EF 5.5.7 부착"], "s65": ["제65조 ①"],
    }))
    encoder = _FakeEncoder()
    monkeypatch.setattr(chat, "_model", encoder)
    monkeypatch.setattr(
        chat, "_search_collection",
        lambda *_args: [_rule("2026 제65조", "2026", "s65", collection="rules-2026")],
    )
    sources = [
        {**_rule("2027 CF 5.2", "2027", "cf-5-2"), "rerank_score": 8.0},
        {**_rule("2027 EF 5.5", "2027", "ef-5-5"), "rerank_score": 8.0},
        {**_rule("2027 EF 5.5", "2027", "ef-5-5"), "rerank_score": 8.0},
        {**_rule("2026 제28조", "2026", "s28"), "rerank_score": 2.0},
    ]

    expanded = chat._expand_rule_chapters(sources)

    # 조각 하나의 순위는 CF 5.2 가 앞서지만 점수를 합치면 EF 5.5 가 기준이다.
    assert encoder.texts == ["EF 5.5.1 TSAC\nEF 5.5.7 부착"]
    assert [s["post_id"] for s in expanded] == ["cf-5-2", "ef-5-5", "s65"]
    assert expanded[0]["content"] == "2027 CF 5.2 본문"


def test_rule_sections_are_not_expanded_for_a_single_year(monkeypatch):
    qdrant = _SectionQdrant({})
    monkeypatch.setattr(chat, "_qdrant", qdrant)
    sources = [_rule("2027 EF 5.5", "2027", "ef-5-5"), _rule("2027 EF 5.2", "2027", "ef-5-2")]

    assert chat._expand_rule_chapters(sources) == sources
    assert qdrant.calls == []


class _ChapterQdrant(_SectionQdrant):
    def __init__(self, sections, chapters):
        super().__init__(sections)
        self.chapters = chapters
        self.scrolls = []

    def scroll(self, collection_name, scroll_filter, limit, offset, with_payload, with_vectors):
        chapter = scroll_filter.must[0].match.value
        self.scrolls.append((collection_name, chapter))
        # 순서를 뒤집어 돌려줘도 절 번호, 조각 번호 순서로 합쳐야 한다.
        payloads = self.chapters.get((collection_name, chapter), [])
        return [SimpleNamespace(payload=payload, vector=[0.1, 0.2]) for payload in reversed(payloads)], None


def _in(chapter, rule):
    return {**rule, "chapter": chapter}


def _chapter_chunk(post_id, section_num, index, content):
    return {"id": post_id, "section_num": section_num, "chunk_index": index, "content": content}


def test_rule_change_puts_the_whole_chapter_of_each_year_and_moved_clauses(monkeypatch):
    qdrant = _ChapterQdrant(
        {"ef-5-5": ["[EF 5] > EF 5.5\nEF 5.5.1", "[EF 5] > EF 5.5\nEF 5.5.5"]},
        {
            ("rules-2027", "EF 5"): [
                _chapter_chunk("ef-5-10", "EF 5.10", 0, "[EF 5] > EF 5.10\nEF 5.10.1"),
                _chapter_chunk("ef-5-5", "EF 5.5", 1, "[EF 5] > EF 5.5\nEF 5.5.5"),
                _chapter_chunk("ef-5-5", "EF 5.5", 0, "[EF 5] > EF 5.5\nEF 5.5.1"),
                _chapter_chunk("ef-5-3", "EF 5.3", 0, "[EF 5] > EF 5.3\nEF 5.3.3 15분"),
            ],
            ("rules-2026", "12장"): [
                _chapter_chunk("s65", 65, 0, "[제65조]\n⑤ 철판 2mm"),
                _chapter_chunk("s64", 64, 0, "[제64조]\n② AIR 분리"),
            ],
        },
    )
    monkeypatch.setattr(chat, "_qdrant", qdrant)
    monkeypatch.setattr(chat, "_model", _FakeEncoder())
    moved_searches = []
    s52 = {**_in("10장", _rule("2026 제52조", "2026", "s52", collection="rules-2026")), "score": 0.8}
    s46 = {**_in("10장", _rule("2026 제46조", "2026", "s46", collection="rules-2026")), "score": 0.7}
    t33 = {**_in("T 3", _rule("2027 T 3.3", "2027", "t-3-3", collection="rules-2027")), "score": 0.9}

    def fake_search(vector, col_name, limit, min_score, qf):
        if qf is None:  # 다른 연도의 짝 찾기
            return [{**_in("12장", _rule("2026 제65조", "2026", "s65", collection="rules-2026")), "score": 0.8}]
        moved_searches.append((col_name, qf.must_not[0].match.value, min_score))
        return [s52, s46] if col_name == "rules-2026" else [t33]

    monkeypatch.setattr(chat, "_search_collection", fake_search)
    qna = {"source": "Q&A", "content": "[답변] 예", "url": "", "score": 0.4, "collection": "qna", "post_id": 1}
    sources = [
        _in("EF 5", _rule("2027 EF 5.5", "2027", "ef-5-5", collection="rules-2027")),
        qna,
        _in("EF 5", _rule("2027 EF 5.3", "2027", "ef-5-3", collection="rules-2027")),
        _in("T 3", _rule("2027 T 3.7", "2027", "t-3-7", collection="rules-2027")),
        _in("13장", _rule("2026 제67조", "2026", "s67", collection="rules-2026")),
    ]

    expanded = chat._expand_rule_chapters(sources)

    assert [s["post_id"] for s in expanded] == ["ef-5-5", 1, "t-3-7", "s65", "s52", "t-3-3"]
    assert expanded[0]["content"] == (
        "[EF 5] > EF 5.3\nEF 5.3.3 15분\n\n"
        "[EF 5] > EF 5.5\nEF 5.5.1\nEF 5.5.5\n\n"
        "[EF 5] > EF 5.10\nEF 5.10.1"
    )
    assert expanded[3]["content"] == "[제64조]\n② AIR 분리\n\n[제65조]\n⑤ 철판 2mm"
    assert expanded[0]["chapter_expanded"] and expanded[3]["chapter_expanded"]
    assert sorted(qdrant.scrolls) == [("rules-2026", "12장"), ("rules-2027", "EF 5")]
    # 장 밖에서만, 다른 연도의 장을 빼고 찾는다.  0.75 아래(제46조)는 넣지 않는다.
    assert {(col, chapter) for col, chapter, _ in moved_searches} == {("rules-2026", "12장"), ("rules-2027", "EF 5")}
    assert all(min_score == chat.RULE_MOVED_MIN_SCORE for _, _, min_score in moved_searches)


def test_a_chapter_too_long_falls_back_to_its_section(monkeypatch):
    monkeypatch.setattr(chat, "RULE_CHAPTER_MAX_CHUNKS", 1)
    qdrant = _ChapterQdrant(
        {"ef-5-5": ["EF 5.5.1"], "s65": ["제65조 ⑤"]},
        {
            ("rules-2027", "EF 5"): [_chapter_chunk("ef-5-5", "EF 5.5", 0, "EF 5.5.1"), _chapter_chunk("ef-5-3", "EF 5.3", 0, "EF 5.3.3")],
            ("rules-2026", "12장"): [_chapter_chunk("s65", 65, 0, "제65조 ⑤")],
        },
    )
    monkeypatch.setattr(chat, "_qdrant", qdrant)
    monkeypatch.setattr(chat, "_model", _FakeEncoder())
    moved_searches = []

    def fake_search(vector, col_name, limit, min_score, qf):
        if qf is not None:
            moved_searches.append(col_name)
        return []

    monkeypatch.setattr(chat, "_search_collection", fake_search)
    sources = [
        _in("EF 5", _rule("2027 EF 5.5", "2027", "ef-5-5", collection="rules-2027")),
        _in("12장", _rule("2026 제65조", "2026", "s65", collection="rules-2026")),
    ]

    expanded = chat._expand_rule_chapters(sources)

    assert [s["content"] for s in expanded] == ["EF 5.5.1", "제65조 ⑤"]
    assert [s["chapter_expanded"] for s in expanded] == [False, True]
    # 장을 통째로 넣은 연도가 하나뿐이면 옮겨진 조항은 찾지 않는다.
    assert moved_searches == []


def test_rule_change_prompt_asks_for_a_clause_by_clause_comparison():
    sources = [_rule("2027 EF 5.5", "2027", "ef-5-5"), _rule("2026 제65조", "2026", "s65")]

    prompt = chat._build_prompt("2027년에 축전지 박스 규정 달라진 점", sources, compare_rule_years=True)
    plain = chat._build_prompt("2027년에 축전지 박스 규정 달라진 점", sources)

    assert "연도에 따라 달라진 점을 묻는 질문" in prompt
    assert "연도에 따라 달라진 점을 묻는 질문" not in plain


def test_rerouted_model_is_detected():
    assert chat._is_rerouted("gemini-3.7-flash", "models/gemini-3.8-flash") is True
    assert chat._is_rerouted("gemini-3.8-flash", "gemini-3.8-flash-001") is False
    assert chat._is_rerouted("gemini-3.8-flash", None) is False


def _chunk(text=None, finish_reason=None):
    reason = SimpleNamespace(name=finish_reason) if finish_reason else None
    parts = [SimpleNamespace(text=text, thought=False)] if text else []
    candidate = SimpleNamespace(
        finish_reason=reason, content=SimpleNamespace(parts=parts)
    )
    return SimpleNamespace(
        text=text, candidates=[candidate], usage_metadata=None, model_version="gemini-3.8-flash"
    )


def _fake_stream_client(monkeypatch, make_chunks):
    class FakeModels:
        @staticmethod
        async def generate_content_stream(**_kwargs):
            return make_chunks()

    monkeypatch.setattr(chat, "_gemini", SimpleNamespace(aio=SimpleNamespace(models=FakeModels())))


def _collect_stream(model_key=None):
    async def run():
        return [
            event
            async for event in chat._stream_gemini(["질문"], model_key or chat.MODEL_CHAIN[0])
        ]

    return asyncio.run(run())


def _event(events, name):
    return [json.loads(e.split("data: ", 1)[1]) for e in events if e.startswith(f"event: {name}\n")]


# 첫 토큰까지 수십 분 걸린 턴이 있었다. 보이는 글자가 나오기 전에 기한을 넘기면
# 체인이 다음 모델로 넘어갈 수 있도록 timeout 오류로 끝낸다.
def test_silent_model_times_out_before_the_first_token(monkeypatch):
    monkeypatch.setattr(chat, "FIRST_TOKEN_TIMEOUT_S", 0.05)

    async def chunks():
        await asyncio.sleep(5)
        yield _chunk("늦은 답")

    _fake_stream_client(monkeypatch, chunks)
    events = _collect_stream()

    errors = _event(events, "error")
    assert len(errors) == 1
    assert errors[0]["code"] == "timeout"
    assert not _event(events, "token")


def test_truncated_answer_gets_a_notice(monkeypatch):
    async def chunks():
        yield _chunk("답변 앞부분")
        yield _chunk(None, finish_reason="MAX_TOKENS")

    _fake_stream_client(monkeypatch, chunks)
    events = _collect_stream()

    tokens = _event(events, "token")
    assert tokens[0] == "답변 앞부분"
    assert "길이 제한" in tokens[-1]
    assert _event(events, "usage")[0]["finish_reason"] == "MAX_TOKENS"


def test_complete_answer_has_no_notice(monkeypatch):
    async def chunks():
        yield _chunk("완성된 답변", finish_reason="STOP")

    _fake_stream_client(monkeypatch, chunks)
    events = _collect_stream()

    assert _event(events, "token") == ["완성된 답변"]
    assert not _event(events, "error")


def test_no_visible_text_is_an_error_so_the_chain_falls_back(monkeypatch):
    async def chunks():
        yield _chunk(None, finish_reason="SAFETY")

    _fake_stream_client(monkeypatch, chunks)
    events = _collect_stream()

    errors = _event(events, "error")
    assert len(errors) == 1
    assert "SAFETY" in errors[0]["message"]


def test_eval_can_exclude_the_source_qna_post(monkeypatch):
    seen = {}

    async def no_rewrite(_query, _history):
        return None

    async def capture_rerank(_query, sources, _limit, _search_query=None, **_kwargs):
        seen["sources"] = sources
        return sources

    async def fake_stream(_contents, model_key, fallback_from=None, **_kwargs):
        yield 'event: token\ndata: "답"\n\n'
        yield f'event: usage\ndata: {{"resolved_model":"{model_key}"}}\n\n'

    hits = [
        {"source": "a", "content": "a", "url": "", "score": 0.9, "collection": "qna", "post_id": 11, "source_key": "a"},
        {"source": "b", "content": "b", "url": "", "score": 0.8, "collection": "qna", "post_id": 12, "source_key": "b"},
    ]
    monkeypatch.setattr(chat, "_rewrite_query", no_rewrite)
    monkeypatch.setattr(chat, "_rerank_results", capture_rerank)
    monkeypatch.setattr(chat, "_stream_gemini", fake_stream)
    monkeypatch.setattr(
        chat, "search_with_metadata", lambda *_a, **_k: (list(hits), {"status": "ok", "failed_collections": {}})
    )
    monkeypatch.setattr(chat, "is_model_available", lambda key: True)

    async def run():
        return [e async for e in chat.search_and_stream("질문", exclude_qna_post_ids={11})]

    asyncio.run(run())
    assert [s["post_id"] for s in seen["sources"]] == [12]


# 문장 질문에서는 부품 번호를 다룬 글의 코사인이 0.5 아래로 나오는 일이 많다.
# 부품 번호가 모두 들어 있으면 하한 아래여도 후보로 남긴다 (bench/lexical_arm_bench.py).
def test_part_number_matches_survive_the_cosine_floor(monkeypatch):
    points = [
        SimpleNamespace(vector=[1.0, 0.0], score=0.1, payload={"id": 1, "title": "a", "content": "[질문] UL94 V-0 전선\n[답변]\n가능"}),
        SimpleNamespace(vector=[1.0, 0.0], score=0.1, payload={"id": 2, "title": "b", "content": "[질문] UL94 전선\n[답변]\n가능"}),
        SimpleNamespace(vector=[1.0, 0.0], score=0.1, payload={"id": 3, "title": "c", "content": "[질문] 전선 굵기\n[답변]\n가능"}),
    ]

    class FakeQdrant:
        def query_points(self, **_kwargs):
            return SimpleNamespace(points=points)

    monkeypatch.setattr(chat, "_qdrant", FakeQdrant())
    # query vector is orthogonal to every point: cosine 0
    hits = chat._search_collection(
        [0.0, 1.0], chat.COLLECTIONS["qna"], 5, 0.5, None, query_text="UL94 V-0 써도 되나요?"
    )

    assert [hit["post_id"] for hit in hits] == [1]
    assert hits[0]["lexical_match"] is True
    assert chat._search_collection(
        [0.0, 1.0], chat.COLLECTIONS["qna"], 5, 0.5, None, query_text="전선 굵기 규정"
    ) == []


# 긴 답변은 여러 조각으로 나뉘고, 두 번째 조각부터는 [답변] 표시가 없다. 예전 필터는
# 이를 질문만 있는 글로 보고 버렸다(2026-12-11 기준 답변 글 71개의 조각 297개).
def _qna_point(post_id, chunk_index, content, **extra):
    return SimpleNamespace(
        id=chat.point_id(post_id, chunk_index),
        vector=None,
        score=0.9,
        payload={"id": post_id, "title": f"글 {post_id}", "chunk_index": chunk_index, "content": content, **extra},
    )


class _QnaQdrant:
    def __init__(self, hits, stored, fail_retrieve=False):
        self.hits = hits
        self.stored = {point.id: point for point in stored}
        self.fail_retrieve = fail_retrieve
        self.retrieved = []

    def query_points(self, **_kwargs):
        return SimpleNamespace(points=self.hits)

    def retrieve(self, collection_name, ids, with_payload=True, with_vectors=False):
        self.retrieved.append(list(ids))
        if self.fail_retrieve:
            raise RuntimeError("qdrant down")
        return [self.stored[i] for i in ids if i in self.stored]


def _qna_search(monkeypatch, qdrant):
    monkeypatch.setattr(chat, "_qdrant", qdrant)
    return chat._search_collection([1.0], chat.COLLECTIONS["qna"], 10, 0.0, None)


def test_answer_continuation_chunks_are_kept_with_a_marker(monkeypatch):
    answered_first = _qna_point(1, 0, "[질문] 축전지 박스\n해석 방법?\n\n[답변]\n두 가지가 있습니다.")
    unanswered_first = _qna_point(2, 0, "[질문] 긴 질문\n내용")
    hits = [
        _qna_point(1, 1, "내벽과 외벽의 강성으로 입증합니다."),
        _qna_point(2, 1, "질문이 이어집니다."),
    ]
    qdrant = _QnaQdrant(hits, [answered_first, unanswered_first])

    found = _qna_search(monkeypatch, qdrant)

    assert [hit["post_id"] for hit in found] == [1]
    assert found[0]["content"] == chat.QNA_CONTINUATION_PREFIX + "내벽과 외벽의 강성으로 입증합니다."
    assert "[답변]" in chat._rerank_excerpt(found[0])
    # 두 글의 첫 조각을 한 번에 조회한다.
    assert sorted(qdrant.retrieved[0]) == sorted([answered_first.id, unanswered_first.id])


def test_has_answer_payload_skips_the_lookup(monkeypatch):
    hits = [
        _qna_point(3, 2, "답변 이어짐", has_answer=True),
        _qna_point(4, 1, "질문 이어짐", has_answer=False),
        _qna_point(5, 0, "[질문] 답 없는 글"),
    ]
    qdrant = _QnaQdrant(hits, [])

    found = _qna_search(monkeypatch, qdrant)

    assert [hit["post_id"] for hit in found] == [3]
    assert qdrant.retrieved == []


def test_continuation_lookup_failure_falls_back_to_dropping(monkeypatch):
    hits = [
        _qna_point(1, 1, "이어지는 답변"),
        _qna_point(6, 0, "[질문] 질문\n[답변]\n답"),
    ]
    found = _qna_search(monkeypatch, _QnaQdrant(hits, [], fail_retrieve=True))

    assert [hit["post_id"] for hit in found] == [6]


def test_point_id_matches_the_uploader_scheme():
    import uuid

    assert chat.point_id(11344, 1) == str(uuid.uuid5(uuid.NAMESPACE_URL, "11344_1"))


# 7211번 글은 본문에 붙은 이미지가 base64 텍스트로 수집돼 조각 194개가 전부 이렇다.
def test_base64_chunks_are_never_sources(monkeypatch):
    blob = " ".join(["QIFAgUCBx6JAAI7", "HIlcIHCgQKBAoEC", "gQgCO0gUCBQIFA", "Cp9riPZtQKRaxOf1"] * 20)
    hits = [
        _qna_point(7211, 0, "[질문] SIM 관련 규정\n그림\n\n[답변]\n" + blob),
        _qna_point(7, 0, "[질문] KLS7275H 베어링 QS165 사용\n[답변]\nUL94 V-0 등급이면 됩니다."),
    ]

    found = _qna_search(monkeypatch, _QnaQdrant(hits, []))

    assert [hit["post_id"] for hit in found] == [7]
    assert chat._looks_encoded(blob) is True
    assert chat._looks_encoded("Main Hoop 와 Front Hoop 은 Steel 4130 튜브로 제작") is False


def test_part_number_match_is_whole_token():
    assert chat._contains_code_token("M8 볼트를 쓰세요", "M8")
    assert chat._contains_code_token("규격(m8)", "M8")
    assert not chat._contains_code_token("M80 볼트", "M8")
    assert not chat._contains_code_token("gQgCO0M8xYz", "M8")


# 체인 마지막 모델은 넘길 곳이 없어 45초 기한이 답을 버리는 일만 한다.
def test_only_the_last_model_gets_the_long_first_text_deadline(monkeypatch):
    deadlines = []

    async def fake_stream(_contents, model_key, fallback_from=None, first_text_timeout_s=None):
        deadlines.append((model_key, first_text_timeout_s))
        if model_key != chat.MODEL_CHAIN[-1]:
            yield 'event: error\ndata: {"provider":"gemini","code":"timeout"}\n\n'
            return
        yield 'event: token\ndata: "답"\n\n'

    _routing_harness(monkeypatch, fake_stream)

    assert deadlines == [(key, None) for key in chat.MODEL_CHAIN[:-1]] + [
        (chat.MODEL_CHAIN[-1], chat.LAST_MODEL_FIRST_TOKEN_TIMEOUT_S)
    ]


def test_a_longer_first_text_deadline_lets_slow_thinking_finish(monkeypatch):
    monkeypatch.setattr(chat, "FIRST_TOKEN_TIMEOUT_S", 0.05)

    async def chunks():
        await asyncio.sleep(0.2)
        yield _chunk("생각이 긴 답", finish_reason="STOP")

    _fake_stream_client(monkeypatch, chunks)

    async def run():
        return [e async for e in chat._stream_gemini(["질문"], chat.MODEL_CHAIN[-1], first_text_timeout_s=2)]

    events = asyncio.run(run())
    assert _event(events, "token") == ["생각이 긴 답"]
    assert not _event(events, "error")


def test_a_timed_out_stream_is_closed_before_the_error_is_yielded(monkeypatch):
    monkeypatch.setattr(chat, "FIRST_TOKEN_TIMEOUT_S", 0.05)
    closed = []

    class SilentStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(5)

        async def aclose(self):
            closed.append(True)

    class FakeModels:
        @staticmethod
        async def generate_content_stream(**_kwargs):
            return SilentStream()

    monkeypatch.setattr(chat, "_gemini", SimpleNamespace(aio=SimpleNamespace(models=FakeModels())))

    async def first_event():
        stream = chat._stream_gemini(["질문"], chat.MODEL_CHAIN[0])
        event = await anext(stream)
        return event, list(closed)

    event, closed_at_error = asyncio.run(first_event())
    assert event.startswith("event: error")
    assert closed_at_error == [True]


# "3D프린터", "12V 배터리" 같은 단위 토큰은 흔해서 하한을 풀면 관련 없는 글이 후보를 채운다.
def test_measurement_tokens_do_not_lift_the_cosine_floor(monkeypatch):
    points = [
        SimpleNamespace(vector=[1.0, 0.0], score=0.1, payload={"id": 1, "title": "a", "content": "[질문] 3D프린터 출력물\n[답변]\n가능"}),
        SimpleNamespace(vector=[1.0, 0.0], score=0.1, payload={"id": 2, "title": "b", "content": "[질문] UL94 12V 배터리\n[답변]\n가능"}),
        SimpleNamespace(vector=[1.0, 0.0], score=0.1, payload={"id": 3, "title": "c", "content": "[질문] UL94 난연\n[답변]\n가능"}),
    ]

    class FakeQdrant:
        def query_points(self, **_kwargs):
            return SimpleNamespace(points=points)

    monkeypatch.setattr(chat, "_qdrant", FakeQdrant())

    def search(query):
        hits = chat._search_collection([0.0, 1.0], chat.COLLECTIONS["qna"], 5, 0.5, None, query_text=query)
        return [hit["post_id"] for hit in hits]

    assert search("3D프린터로 만든 부품 난연 규정") == []
    assert search("UL94 12V 배터리 케이스") == [2, 3]
    assert chat._floor_exempt_tokens("3D 12V 600V 10mm 80kW 110dBC M8 UL94 V-0 6910ZZ") == ["M8", "UL94", "V-0", "6910ZZ"]


def test_dense_fallback_keeps_the_cosine_floor(monkeypatch):
    class FlakyQdrant:
        def query_points(self, **kwargs):
            if "prefetch" in kwargs:
                raise RuntimeError("text index missing")
            return SimpleNamespace(points=[
                SimpleNamespace(vector=None, score=0.9, payload={"id": 1, "title": "a", "content": "[질문] q\n[답변]\n가까움"}),
                SimpleNamespace(vector=None, score=0.1, payload={"id": 2, "title": "b", "content": "[질문] q\n[답변]\n먼 글"}),
            ])

    monkeypatch.setattr(chat, "_qdrant", FlakyQdrant())
    errors = {}
    hits = chat._search_collection(
        [1.0], chat.COLLECTIONS["qna"], 5, 0.5, None, query_text="방화벽 재질", error_sink=errors
    )

    assert [hit["post_id"] for hit in hits] == [1]
    assert "degraded to dense" in errors[chat.COLLECTIONS["qna"]]


def test_rerank_status_is_null_when_there_is_nothing_to_rerank(monkeypatch):
    async def no_rewrite(_query, _history):
        return None

    async def fake_stream(_contents, model_key, fallback_from=None, **_kwargs):
        yield 'event: token\ndata: "답"\n\n'

    one = [{"source": "a", "content": "a", "url": "", "score": 0.9, "collection": "qna", "post_id": 1, "source_key": "a"}]
    monkeypatch.setattr(chat, "_rewrite_query", no_rewrite)
    monkeypatch.setattr(chat, "_stream_gemini", fake_stream)
    monkeypatch.setattr(
        chat, "search_with_metadata", lambda *_a, **_k: (list(one), {"status": "ok", "failed_collections": {}})
    )
    monkeypatch.setattr(chat, "is_model_available", lambda key: True)

    async def run():
        return [e async for e in chat.search_and_stream("질문")]

    retrieval = _event(asyncio.run(run()), "retrieval")[0]
    assert retrieval["reranked"] is None
