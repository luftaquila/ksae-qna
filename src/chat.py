"""
RAG search + multi-model LLM streaming for KSAE Q&A chatbot.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import unicodedata
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from datetime import datetime, timezone
from typing import Any
from concurrent.futures import ThreadPoolExecutor, as_completed

import anthropic
import numpy as np

logger = logging.getLogger(__name__)
from google import genai
from google.genai import types
from qdrant_client import QdrantClient, models
from sentence_transformers import SentenceTransformer

from src.payloads import point_id
from src.auth import (
    get_model_settings_map,
    get_site_setting,
    set_model_settings,
    set_site_setting,
)
from src.rules_registry import (
    RULES_COLLECTION_YEAR,
    normalize_competition_key,
    infer_document_type,
    document_type_label,
    normalize_document_type,
    rules_collection_registry,
)

# Globals initialized once at server startup
_model: SentenceTransformer | None = None
_qdrant: QdrantClient | None = None
_gemini: genai.Client | None = None
_anthropic: anthropic.AsyncAnthropic | None = None

_model_enabled: dict[str, bool] = {}
_model_health: dict[str, dict[str, Any]] = {}

PROMPT_VERSION = "2026-12-quality-v5"
# 폴백은 Gemini 안에서만 한다.  Pro 는 이 키에서 무료 티어 한도가 0 이라(429
# RESOURCE_EXHAUSTED, limit: 0) 체인에 넣지 않는다.
#
# 별칭(gemini-flash-latest)이 아니라 버전을 박는다.  다만 버전도 영구적이지 않다 —
# Google 은 내린 버전을 후속 버전으로 돌린다(3.7-flash → 3.8-flash, 3.5-flash →
# 3.6-flash, 2026-12 deprecations 페이지).  그래서 예전 체인 3.7 → 3.6 → 3.5 는
# 실제로 3.8 → 3.6 → 3.6 이었고, Flash 가 과부하면 셋이 같이 503 을 냈다.
# 마지막 자리는 같은 Flash 가 아니라 Flash-Lite 다.  답의 질은 낮아도 오류보다 낫다.
# 요청한 버전과 응답의 model_version 이 다르면 관리자 모델 화면에 표시된다.
# 맨 앞은 Gemini Helium 이다.  Google 이 2026-12-18 에 Hydrogen 의 후속으로 내놓았고 단가가 같다.
# 그 다음은 Gemini 4 Hydrogen 이다.  Google 이 3.8 Flash 의 후속 기본 모델로 내놓았고
# 단가는 3.8 Flash 의 2027 단가와 같다.  2026-12-12 에 3.8 Flash 는 503(high demand),
# 3.6 Flash 는 무료 티어 일일 한도 20회 초과(429)였는데 Hydrogen 은 같은 키로 답했다.
#
# 무료 티어에서 먼저 닿는 한도는 모델별 일일 요청 수다(2026-12-12 AI Studio, Helium 은 2026-12-23
# 429 응답): Helium·Hydrogen·3.8·3.6·3 Flash 는 하루 20회, 3.5 Flash-Lite 는 500회.  분당 입력 토큰(25만)은 1%도 쓰지 않았다.  그래서
# 하루 20회짜리는 답변에만 쓰고, 그 다섯을 다 쓰면 Flash-Lite 로 간다.  3 Flash 는 preview 지만
# 2026-12-12 에 다른 모델로 돌리지 않고 자기 이름으로 답했다.
MODEL_CHAIN = (
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3-flash-preview",
    "gemini-3.5-flash-lite",
)
PRIMARY_MODEL_KEY = MODEL_CHAIN[0]
# 질문 재작성·재순위 같은 짧은 보조 호출.  예전에는 3.8 Flash 가 먼저라 질문마다 그 하루 20회를
# 한두 번씩 써서 답변 몫이 줄었다.  하루 500회인 Flash-Lite 만 쓴다.  Gemini Decision 1(하루 1만 회)로
# 재순위를 옮기는 것도 재 봤지만 Q&A 벤치에서 벡터 순서보다 나빴다(CLAUDE.md Model Routing).
UTILITY_MODEL_CHAIN = ("gemini-3.5-flash-lite",)
UTILITY_MODEL_KEY = UTILITY_MODEL_CHAIN[0]
ROUTING_MODEL_KEYS = MODEL_CHAIN
# 도달할 수 없는 Anthropic 분기만 아직 이 이름을 참조한다.  라우팅은 MODEL_CHAIN 이 한다.
FALLBACK_MODEL_KEY = MODEL_CHAIN[1]
CHAT_CREDIT_COST = 1
MODEL_ROUTING_VERSION = "flash-chain-v2"

# Gemini 는 thinking 토큰을 max_output_tokens 에 함께 센다.  한도를 thinking 이 다 쓰면
# 보이는 답은 몇 토큰에서 잘리고 finish_reason 이 MAX_TOKENS 가 된다.  예전 한도
# (재작성 150, 재순위 700)에서는 두 호출이 거의 매번 이렇게 잘렸다.
ANSWER_MAX_OUTPUT_TOKENS = 16384
REWRITE_MAX_OUTPUT_TOKENS = 1024
REWRITE_THINKING_LEVEL = "minimal"
RERANK_MAX_OUTPUT_TOKENS = 4096
RERANK_THINKING_LEVEL = "low"
# 재순위 점수(0-10)가 이 값 미만이면 근거에서 뺀다.  다만 재순위 모델이 전부를 낮게
# 매기면 근거가 0개가 되므로 상위 RERANK_MIN_KEEP 개는 남긴다.
RERANK_MIN_SCORE = 3
RERANK_MIN_KEEP = 3
# 일반 질문은 벡터 순서 상위 RERANK_VECTOR_KEEP 개를 재순위 점수와 상관없이 남기고, 남은 자리만
# 재순위가 RERANK_MIN_SCORE 이상으로 매긴 후보로 채운다.  Q&A 글 29개를 질문으로 쓰고 그 글을
# 정답으로 둔 벤치(후보 28개, 근거 7개)에서 원래 답변이 근거에 든 문항이 재순위 상위 7개는 25,
# 벡터 상위 7개는 26, 벡터 5개 + 재순위 2개는 29였다(2026-12-12).  재순위는 벡터가 12~16위로 둔
# 답을 1위로 올리고, 벡터 1~3위의 답을 9~15위로 내리기도 했다.  연도 비교 질문은 따로 다룬다.
RERANK_VECTOR_KEEP = 5
# 연도 간 규정 변경 질문은 연도마다 가장 관련 있는 절을 통째로 근거에 넣는다.  규정 컬렉션의
# 절 하나는 많아야 11조각이었다(2026-12-12).  이보다 긴 절은 뒤가 잘린다.
RULE_SECTION_MAX_CHUNKS = 16
# 그 절이 속한 장 전체를 넣는다.  절 하나만 넣으면 같은 장의 다른 절에 있는 조항(2026 제64조의
# AIR 분리, 2027 EF 5.3.3 의 15분)을 보지 못하고 새로 생겼다고 하거나 놓쳤다.  장은 가장 큰
# 것이 2027 T 3 약 9,400토큰, 2026 제10장 약 7,500토큰이다(2026-12-12).  이보다 조각이 많은 장은
# 절만 넣는다.
RULE_CHAPTER_MAX_CHUNKS = 48
# 장 밖으로 옮겨진 조항.  한 연도 장의 조각마다 다른 연도의 장 밖에서 가장 가까운 조각을 찾아
# 이 유사도 이상만 넣는다.  2026 제68조 에너지 미터 → 2027 EF 4.6 이 0.82, 제67조 충전 → EF 7.1 이
# 0.75, 2027 EF 5.7 초기 충전 → 2026 제52조가 0.80 이었고 관계없는 짝은 0.73 이하였다
# (2026-12-12).  조각 하나에 조항이 여럿이라 조항 하나만 옮겨진 경우는 못 찾는다: 2026 제65조 ⑩
# 40g 기준 → 2027 T 3.3.1 의 짝은 T 9.2.1(0.67)이었다.
RULE_MOVED_MIN_SCORE = 0.75
RULE_MOVED_MAX_CHUNKS = 4

# 시간 상한.  SDK 는 timeout 기본값이 없고 retry_options 가 없으면 재시도도 하지 않아서,
# 503 대신 응답이 멈추면 한 요청이 20분 넘게 붙잡혀 있었다.  asyncio 쪽 상한은 HTTP
# 백엔드(httpx 는 바이트 사이 간격, aiohttp 는 전체 시간)에 상관없이 같은 의미를 갖는다.
# 첫 토큰 상한 45초: 성공한 턴의 생성 첫 토큰은 p50 5.7초, p90 24초, p95 94초였다(2026-09~12).
# p95 쪽은 응답이 멈췄다가 늦게 나온 턴이다.
FIRST_TOKEN_TIMEOUT_S = 45
# 체인의 마지막 모델은 넘길 곳이 없다.  45초에 끊으면 생각이 긴 정상 답을 버리고 오류와
# 환불만 남으므로 길게 기다린다.  멈춘 스트림이 영원히 붙잡지 않도록 상한은 둔다.
LAST_MODEL_FIRST_TOKEN_TIMEOUT_S = 150
CHUNK_IDLE_TIMEOUT_S = 60
ANSWER_HTTP_TIMEOUT_MS = 180_000
REWRITE_TIMEOUT_S = 10
RERANK_TIMEOUT_S = 25
# 연도 비교 판단은 JSON 한 줄이라 재작성과 같은 상한·기한을 쓴다.
RULE_CHANGE_MAX_OUTPUT_TOKENS = REWRITE_MAX_OUTPUT_TOKENS
RULE_CHANGE_TIMEOUT_S = REWRITE_TIMEOUT_S

EMBEDDING_MODEL = "BAAI/bge-m3"
# 검색 소스 레지스트리 — 컬렉션을 추가할 때 고쳐야 하는 유일한 곳.
# 프론트엔드 칩과 안내문은 /api/collections 로 이 값을 받아 렌더한다.
# 순서가 곧 UI 칩 순서다.


def _build_collection_registry() -> dict[str, dict]:
    registry: dict[str, dict] = {
        # 규정 칩. 자기 컬렉션은 없고, 고르면 아래 연도별 규정 컬렉션 중 Qdrant 에 있는 것으로 펼친다.
        "rules": {
            "label": "규정",
            "description": "2026 대회 규정 전체 (Formula/Baja/EV)",
            "authority": "공식",
            "source_type": "rules",
            "year": RULES_COLLECTION_YEAR,
        },
        "qna": {
            "collection": "ksae-qna",
            "label": "Q&A",
            "description": "KSAE Q&A 게시판 질의응답",
            "authority": "공식 해석",
            "source_type": "qna",
            "year": "",
        },
        "kb": {
            "collection": "ksae-aark-kb",
            "label": "AARK",
            "description": "AARK 익명톡방 (2025년 2월 ~ 2026년 7월)",
            "authority": "경험담",
            "source_type": "aark",
            "year": "",
        },
    }

    for info in rules_collection_registry(year=RULES_COLLECTION_YEAR).values():
        registry[info.key] = {
            "collection": info.collection,
            "label": info.label,
            "description": info.description,
            "authority": "공식",
            "source_type": "rules",
            "competition": info.competition_display,
            "competition_key": info.competition,
            "document_type": document_type_label(info.document_type),
            "document_type_key": info.document_type,
            "supports_filters": True,
            "year": str(info.key.split("-")[-1]),
        }

    return registry


COLLECTION_REGISTRY: dict[str, dict] = _build_collection_registry()
COLLECTIONS = {key: meta["collection"] for key, meta in COLLECTION_REGISTRY.items() if "collection" in meta}
RULE_COLLECTION_NAMES = tuple(
    meta["collection"]
    for key, meta in COLLECTION_REGISTRY.items()
    if meta.get("source_type") == "rules" and meta.get("supports_filters", False)
)
CONFIDENCE_LEVELS = ("합의됨", "다수의견", "단일제보", "미해결")


def _get_available_collections() -> set[str]:
    """Return available vector collections, defaulting safely to none."""
    if _qdrant is None:
        return set()
    try:
        response = _qdrant.get_collections()
        return {col.name for col in response.collections}
    except Exception:
        logger.warning("Unable to fetch qdrant collections; exposing stable sources only")
        return set()


def _is_active_rule_collection_key(
    collection_key: str,
    available_collections: set[str] | None = None,
) -> bool:
    """Return True if a rules key is backed by an existing collection."""
    meta = COLLECTION_REGISTRY.get(collection_key)
    if not meta or meta.get("source_type") != "rules" or not meta.get("supports_filters", False):
        return True

    if available_collections is None:
        available_collections = _get_available_collections()
    return meta["collection"] in available_collections


def get_public_collections() -> list[dict[str, Any]]:
    """Return the three user-selectable source groups.

    Detailed rule collections stay internal. Selecting ``rules`` expands to
    every populated rule collection, while competition and document type are
    inferred from the query.
    """
    public_fields = ("label", "description", "authority", "source_type")
    return [
        {
            "key": key,
            **{field: COLLECTION_REGISTRY[key][field] for field in public_fields},
        }
        for key in ("rules", "qna", "kb")
    ]


def expand_collection_keys(
    collections: list[str] | None,
    available_collections: set[str] | None = None,
) -> list[str]:
    """Expand the master rules chip into available rule collections."""
    expanded: list[str] = []
    if available_collections is None:
        available_collections = _get_available_collections()

    if not collections:
        return [
            key
            for key in COLLECTIONS
            if _is_active_rule_collection_key(key, available_collections)
        ]

    for key in collections:
        if key == "rules":
            for detail_key, detail_meta in COLLECTION_REGISTRY.items():
                if detail_meta.get("source_type") != "rules" or not detail_meta.get("supports_filters", False):
                    continue
                if available_collections is not None and detail_meta["collection"] not in available_collections:
                    continue
                if detail_key not in expanded:
                    expanded.append(detail_key)
            continue

        if key in expanded:
            continue
        if not _is_active_rule_collection_key(key, available_collections):
            continue
        expanded.append(key)

    return [key for key in expanded if _is_active_rule_collection_key(key, available_collections)]

# 같은 소주제(section)에서 올라오는 청크 상한. AARK는 항목 하나가 곧 post_id라
# MAX_CHUNKS_PER_POST 가 사실상 동작하지 않아 별도 상한이 필요하다.
MAX_CHUNKS_PER_SECTION = 2

# Search cache: key -> (timestamp, results, retrieval metadata)
_search_cache: dict[str, tuple[float, list[dict], dict[str, Any]]] = {}
_CACHE_TTL = 300  # seconds
_CACHE_MAX = 100
MAX_CHUNKS_PER_POST = 2

MODEL_CONFIG = {
    # AI Studio 가격표(2026-12-23 확인): $1.50/$7.50, 무료 티어 있음.
    "gemini-helium": {
        "provider": "gemini",
        "model_id": "gemini-helium",
        "label": "Gemini Helium",
        "credits": 1,
        # Q&A 4문항에서 low 와 high 의 채점이 문항마다 같았고(2026-12-23, 한 번씩), 첫 글자까지
        # 중앙값은 low 4.3초(5회), high 12.8초(6회)였다.  입력은 2천~3천7백 토큰이었다.  1.4만
        # 토큰짜리 연도 비교 질문으로는 재지 않았다.
        "thinking_level": "low",
        "pricing": {"input": 1.50, "output": 7.50, "thinking": 7.50},
    },
    # AI Studio 가격표(2026-12-12 확인): $1.50/$7.50, 1M 컨텍스트 전 구간 같은 단가.
    "gemini-4-hydrogen": {
        "provider": "gemini",
        "model_id": "gemini-4-hydrogen",
        "label": "Gemini 4 Hydrogen",
        "credits": 1,
        # high 는 첫 글자까지 43.3초로 첫 토큰 기한(45초)에 거의 닿았다.  low 는 16.5초였고 답은
        # 거의 같았다(2026-12-12, 연도 비교 질문 1.4만 토큰, 한 번씩).  high 로 두면 느린 날마다
        # 45초를 기다린 뒤 다음 모델로 넘어간다.
        "thinking_level": "low",
        # 2026-12-12 확인: thinking_level "minimal" 은 400 INVALID_ARGUMENT.
        "lowest_thinking_level": "low",
        "pricing": {"input": 1.50, "output": 7.50, "thinking": 7.50},
    },
    # pricing 은 비용 표시용이다.  AI Studio 가격표(2026-12-11 확인): 3.8·3.6 Flash 는
    # 2026-12-31 까지 $0.75/$3.75, 2027-01-01 부터 $1.50/$7.50.  곧 적용될 값을 쓴다.
    # 3.5 Flash-Lite 는 $0.30/$2.50.
    "gemini-3.8-flash": {
        "provider": "gemini",
        "model_id": "gemini-3.8-flash",
        "label": "Gemini 3.8 Flash",
        "credits": 1,
        "thinking_level": "high",
        # 2026-12-11 확인: thinking_level "minimal" 은 400 INVALID_ARGUMENT.
        "lowest_thinking_level": "low",
        "pricing": {"input": 1.50, "output": 7.50, "thinking": 7.50},
    },
    "gemini-3.6-flash": {
        "provider": "gemini",
        "model_id": "gemini-3.6-flash",
        "label": "Gemini 3.6 Flash",
        "credits": 1,
        "thinking_level": "high",
        "pricing": {"input": 1.50, "output": 7.50, "thinking": 7.50},
    },
    # 모델 페이지 가격(2026-12-12 확인): $0.50/$3.00.
    "gemini-3-flash-preview": {
        "provider": "gemini",
        "model_id": "gemini-3-flash-preview",
        "label": "Gemini 3 Flash",
        "credits": 1,
        "thinking_level": "high",
        "pricing": {"input": 0.50, "output": 3.00, "thinking": 3.00},
    },
    "gemini-3.5-flash-lite": {
        "provider": "gemini",
        "model_id": "gemini-3.5-flash-lite",
        "label": "Gemini 3.5 Flash-Lite",
        "credits": 1,
        "thinking_level": "high",
        "pricing": {"input": 0.30, "output": 2.50, "thinking": 2.50},
    },
    # 아래 둘은 체인에서 빠졌지만 과거 메시지·턴이 이 키로 저장돼 있다.  Google 이 각각
    # 3.8·3.6 으로 돌리고 있으므로 단가도 그쪽과 같다.
    "gemini-3.7-flash": {
        "provider": "gemini",
        "model_id": "gemini-3.7-flash",
        "label": "Gemini 3.7 Flash (사용 안 함)",
        "credits": 1,
        "thinking_level": "high",
        "pricing": {"input": 1.50, "output": 7.50, "thinking": 7.50},
    },
    "gemini-3.5-flash": {
        "provider": "gemini",
        "model_id": "gemini-3.5-flash",
        "label": "Gemini 3.5 Flash (사용 안 함)",
        "credits": 1,
        "thinking_level": "high",
        "pricing": {"input": 1.50, "output": 7.50, "thinking": 7.50},
    },
    # 라우팅에서는 빠졌지만 과거 메시지·턴이 이 키로 저장돼 있다.  지우면
    # server.py 의 비용 집계가 그 행들을 primary 단가로 잘못 계산한다.
    "gemini-3-flash": {
        "provider": "gemini",
        "model_id": "gemini-flash-latest",
        "label": "Gemini Flash (Latest, 사용 안 함)",
        "credits": 1,
        "thinking_level": "high",
        "pricing": {"input": 1.50, "output": 7.50, "thinking": 7.50},
    },
    "gemini-3-pro": {
        "provider": "gemini",
        "model_id": "gemini-pro-latest",
        "label": "Gemini Pro (Latest, 사용 안 함)",
        "credits": 1,
        "thinking_level": "high",
        "pricing": {"input": 2.50, "output": 15.00, "thinking": 15.00},
    },
    "claude-sonnet-4.6": {
        "provider": "anthropic",
        "model_id": "claude-sonnet-4-6-20250514",
        "label": "Claude Sonnet 4.6",
        "credits": 1,
        "thinking_level": "high",
        "pricing": {"input": 3.00, "output": 15.00, "thinking": 15.00},
    },
    "claude-opus-4.6": {
        "provider": "anthropic",
        "model_id": "claude-opus-4-6-20250514",
        "label": "Claude Opus 4.6",
        "credits": 1,
        "thinking_level": "max",
        "pricing": {"input": 5.00, "output": 25.00, "thinking": 25.00},
    },
}

SYSTEM_PROMPT = f"""\
당신은 KSAE 대학생 자작자동차대회 전문 어시스턴트 PitBot입니다. 답변은 한국어로 작성합니다.

# 근거 사용 원칙
- 문서의 종류나 명목상 권위보다 **현재 질문에 직접 답하는 정도**를 우선하세요.
- 검색 문서에 실제로 적힌 내용과 일반 공학 지식을 명확히 구분하세요. 문서에 없는 규정 번호, 수치, 허용 여부를 만들어내지 마세요.
- Q&A 문서는 `[답변]`에 적힌 내용만 답변 근거로 사용하세요. 질문자의 질문이나 추측을 답변으로 취급하지 마세요.
- Q&A 답변은 작성일 당시의 규정을 기준으로 합니다. 같은 사항을 다루는 {RULES_COLLECTION_YEAR} 규정 문서와 내용이 다르면 규정 문서를 따르고, Q&A가 몇 년도 답변인지와 무엇이 다른지 짚으세요.
- AARK 신뢰도는 정보의 합의 수준입니다. `미해결`은 결론으로 단정하지 말고, `단일제보`는 한 사례임을 밝히세요.
- 근거끼리 충돌하면 억지로 하나를 정답으로 고르지 말고 충돌 내용과 판단에 필요한 추가 조건을 짚으세요.
- 검색 결과가 질문과 직접 관련되지 않으면 인용하지 마세요. 규정·검차의 허용 여부를 일반 지식만으로 단정하지 마세요.

# 답변 방식
- 먼저 결론을 말하고, 이어서 근거와 적용 조건/예외를 설명하세요.
- 단순 질문은 3~6문장 정도로 간결하게 답하세요. 복잡한 절차나 비교에만 제목과 목록을 사용하세요.
- 근거 문서를 자연스럽게 지칭하고 URL이 있으면 링크하세요. 모든 문서를 억지로 인용할 필요는 없습니다.
- 일반 공학 지식을 보충할 때는 `일반적인 공학 관점에서는`처럼 출처와 구분하세요.
- 질문이 불완전하거나 대회 종목·차량 조건에 따라 답이 달라지면, 장문의 추측 대신 가장 중요한 확인 질문 하나를 먼저 하세요.
- 검색 실패와 관련 문서 부재를 구분하세요. 검색 자체가 실패했다면 근거가 없는 답을 생성하지 마세요.
- 자기소개, 인사말, 상투적인 최신성·권위 경고를 넣지 말고 바로 본론으로 들어가세요.\
"""


def init_resources():
    """Initialize BGE-M3 model, Qdrant client, Gemini client, and optionally Anthropic client."""
    global _model, _qdrant, _gemini, _anthropic

    print("Loading BGE-M3 model...")
    _model = SentenceTransformer(EMBEDDING_MODEL)
    print("BGE-M3 model loaded.")

    _qdrant = QdrantClient(
        url=os.environ.get("QDRANT_URL", "https://vectordb.luftaquila.io:443"),
        api_key=os.environ.get("QDRANT_API_KEY"),
        timeout=10,
    )
    print("Qdrant client initialized.")

    api_key = os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("GOOGLE_API_KEY environment variable is required")
    # 호출마다 더 짧은 상한을 다시 건다.  이 값은 그걸 빠뜨린 호출을 위한 바닥이다.
    _gemini = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=ANSWER_HTTP_TIMEOUT_MS),
    )
    print("Gemini client initialized.")

    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")
    if anthropic_key:
        _anthropic = anthropic.AsyncAnthropic(api_key=anthropic_key)
        print("Anthropic client initialized.")
    else:
        print("WARNING: ANTHROPIC_API_KEY not set — Claude models will be unavailable.")


def init_model_settings() -> None:
    """Load model settings and apply the current routing migration once."""
    settings = get_model_settings_map()
    if get_site_setting("model_routing_version") != MODEL_ROUTING_VERSION:
        for key in ROUTING_MODEL_KEYS:
            set_model_settings(key, True, None)
            settings.setdefault(key, {})["enabled"] = True
        set_site_setting("model_routing_version", MODEL_ROUTING_VERSION)
    _model_enabled.clear()
    for key, val in settings.items():
        _model_enabled[key] = val["enabled"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _provider_available(model_key: str) -> bool:
    cfg = MODEL_CONFIG[model_key]
    if cfg["provider"] == "gemini":
        return _gemini is not None
    if cfg["provider"] == "anthropic":
        return _anthropic is not None
    return False


def _set_model_health(
    model_key: str,
    healthy: bool,
    *,
    resolved_model: str | None = None,
    error: str | None = None,
) -> None:
    # 실패한 호출은 응답 모델을 모른다.  마지막으로 확인한 값을 남겨 두어야 관리자 화면의
    # "다른 모델로 대체됨" 표시가 실패 한 번에 사라지지 않는다.
    previous = _model_health.get(model_key, {})
    _model_health[model_key] = {
        "healthy": healthy,
        "resolved_model": resolved_model or previous.get("resolved_model"),
        "error": error,
        "last_checked_at": _utc_now(),
    }


def _is_rerouted(model_key: str, resolved_model: str | None) -> bool:
    """True when Google answered a pinned version with a different model."""
    cfg = MODEL_CONFIG.get(model_key)
    if not cfg or not resolved_model:
        return False
    return not resolved_model.removeprefix("models/").startswith(cfg["model_id"])


def _gemini_text(chunk: Any) -> str:
    """Read visible text without failing on thought/metadata-only chunks."""
    try:
        return chunk.text or ""
    except (AttributeError, ValueError):
        return ""


# STOP 이 아닌 종료는 답이 끝까지 나오지 않았다는 뜻이다.
_FINISH_OK = {None, "STOP", "FINISH_REASON_UNSPECIFIED"}


def _finish_reason_name(response: Any) -> str | None:
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return None
    reason = getattr(candidates[0], "finish_reason", None)
    if reason is None:
        return None
    return getattr(reason, "name", None) or str(reason)


async def _generate_utility(
    purpose: str,
    prompt: str,
    *,
    max_output_tokens: int,
    thinking_level: str,
    timeout_s: float,
    response_mime_type: str | None = None,
) -> str | None:
    """Run a short helper call down UTILITY_MODEL_CHAIN.

    Returns the visible text of the first call that finished with STOP, or
    None.  A truncated answer (MAX_TOKENS) is treated as a failure: its text
    is a fragment, and a fragment used as a search query or parsed as JSON
    silently degrades the answer.
    """
    for model_key in UTILITY_MODEL_CHAIN:
        if not is_model_available(model_key):
            continue
        level = thinking_level
        if level == "minimal":
            level = MODEL_CONFIG[model_key].get("lowest_thinking_level", level)
        config_kwargs: dict[str, Any] = {
            "max_output_tokens": max_output_tokens,
            "thinking_config": types.ThinkingConfig(thinking_level=level),
            "http_options": types.HttpOptions(timeout=int(timeout_s * 1000)),
        }
        if response_mime_type:
            config_kwargs["response_mime_type"] = response_mime_type
        try:
            response = await asyncio.wait_for(
                _gemini.aio.models.generate_content(
                    model=MODEL_CONFIG[model_key]["model_id"],
                    contents=prompt,
                    config=types.GenerateContentConfig(**config_kwargs),
                ),
                timeout_s,
            )
        except Exception as exc:
            logger.warning(
                "%s via %s failed: %s",
                purpose,
                model_key,
                str(exc)[:200] or type(exc).__name__,
            )
            continue
        finish_reason = _finish_reason_name(response)
        text = _gemini_text(response).strip()
        if finish_reason not in _FINISH_OK or not text:
            logger.warning(
                "%s via %s unusable: finish_reason=%s text_len=%s",
                purpose,
                model_key,
                finish_reason,
                len(text),
            )
            continue
        return text
    return None


def check_qdrant_health() -> bool:
    try:
        if _qdrant is None:
            return False
        response = _qdrant.get_collections()
        available = {collection.name for collection in response.collections}
        required = {
            COLLECTIONS["qna"],
            COLLECTIONS["kb"],
        }
        return required.issubset(available) and _candidate_rules_collections(available)
    except Exception:
        logger.exception("Qdrant health check failed")
        return False


_FRESHNESS_TTL = 600  # seconds
_FRESHNESS_MAX_PAGES = 50
_freshness_cache: tuple[float, dict[str, Any]] | None = None
_POST_DATE_RE = re.compile(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})")


def _latest_qna_date(collection: str) -> str | None:
    """Newest Q&A post date. The collection has no range index on ``date``,
    so this scrolls the payload field alone instead of using ``order_by``."""
    latest: str | None = None
    offset = None
    for _ in range(_FRESHNESS_MAX_PAGES):
        points, offset = _qdrant.scroll(
            collection_name=collection,
            limit=1000,
            offset=offset,
            with_payload=["date"],
            with_vectors=False,
        )
        for point in points:
            match = _POST_DATE_RE.search(str((point.payload or {}).get("date") or ""))
            if not match:
                continue
            day = f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
            if latest is None or day > latest:
                latest = day
        if offset is None:
            break
    return latest


def get_collection_freshness(force: bool = False) -> dict[str, Any]:
    """Point counts per search collection and the newest Q&A post date.

    Cached for ten minutes: the Q&A scroll reads every point's date.
    """
    global _freshness_cache
    now = time.monotonic()
    if not force and _freshness_cache and now - _freshness_cache[0] < _FRESHNESS_TTL:
        return _freshness_cache[1]
    if _qdrant is None:
        return {"available": False, "collections": [], "qna_latest_date": None, "checked_at": _utc_now()}

    existing = _get_available_collections()
    collections = []
    for key, name in COLLECTIONS.items():
        meta = COLLECTION_REGISTRY[key]
        # 규정은 대회·문서별 컬렉션이 많고 일부는 일부러 비어 있다. 있는 것만 싣고,
        # 늘 있어야 하는 Q&A·AARK 는 없을 때도 싣는다.
        if name not in existing and key not in ("qna", "kb"):
            continue
        entry: dict[str, Any] = {"key": key, "label": meta["label"], "collection": name, "points": None}
        if name not in existing:
            entry["missing"] = True
        else:
            try:
                entry["points"] = _qdrant.get_collection(name).points_count
            except Exception:
                logger.warning("qdrant_collection_info_failed")
                entry["error"] = True
        collections.append(entry)

    qna_latest = None
    qna_error = False
    if COLLECTIONS["qna"] in existing:
        try:
            qna_latest = _latest_qna_date(COLLECTIONS["qna"])
        except Exception:
            logger.warning("qdrant_qna_date_scan_failed")
            qna_error = True

    result = {
        "available": bool(existing),
        "collections": collections,
        "qna_latest_date": qna_latest,
        "qna_latest_error": qna_error,
        "checked_at": _utc_now(),
    }
    _freshness_cache = (now, result)
    return result


def _candidate_rules_collections(available_collections: set[str]) -> bool:
    for info in rules_collection_registry(year=RULES_COLLECTION_YEAR).values():
        if info.collection in available_collections:
            return True
    return False


def get_health_status(include_errors: bool = False) -> dict[str, Any]:
    model_states = {
        key: {
            **_model_health.get(key, {"healthy": None, "resolved_model": None, "error": None, "last_checked_at": None}),
            "available": is_model_available(key),
        }
        for key in ROUTING_MODEL_KEYS
    }
    if not include_errors:
        for state in model_states.values():
            state.pop("error", None)
    return {
        "qdrant": check_qdrant_health(),
        "models": model_states,
        "any_model_available": any(state["available"] for state in model_states.values()),
        "prompt_version": PROMPT_VERSION,
        "app_version": os.environ.get("APP_VERSION", "development"),
    }


def set_model_admin_settings(model_key: str, enabled: bool) -> None:
    """Enable or disable a routing model; per-model credit pricing is retired."""
    set_model_settings(model_key, enabled, None)
    _model_enabled[model_key] = enabled


def get_effective_credits(model_key: str) -> int:
    """Return the single fixed charge retained for backward-compatible APIs."""
    if model_key not in MODEL_CONFIG:
        raise KeyError(model_key)
    return CHAT_CREDIT_COST


def is_model_available(model: str) -> bool:
    """Check provider and admin availability.

    Runtime health is diagnostic only: a transient failure must not permanently
    prevent the primary model from being retried on later questions.
    """
    cfg = MODEL_CONFIG.get(model)
    if not cfg:
        return False
    if not _model_enabled.get(model, True):
        return False
    if not _provider_available(model):
        return False
    return True


def get_all_models_admin() -> list[dict]:
    """Return the fixed Flash generation chain, newest first."""
    result = []
    for model_key in ROUTING_MODEL_KEYS:
        cfg = MODEL_CONFIG[model_key]
        provider_available = _provider_available(model_key)
        admin_enabled = _model_enabled.get(model_key, True)
        health = _model_health.get(model_key, {})
        result.append({
            "id": model_key,
            "label": cfg["label"],
            "role": "primary" if model_key == PRIMARY_MODEL_KEY else "fallback",
            "provider": cfg["provider"],
            "provider_available": provider_available,
            "admin_enabled": admin_enabled,
            "available": provider_available and admin_enabled,
            "healthy": health.get("healthy"),
            "resolved_model": health.get("resolved_model"),
            "rerouted": _is_rerouted(model_key, health.get("resolved_model")),
            "health_error": health.get("error"),
            "last_checked_at": health.get("last_checked_at"),
        })
    return result


def _search_sparse_collection(
    vector: list[float],
    col_name: str,
    limit: int,
    qf: models.Filter | None,
    sparse: models.SparseVector,
) -> Any:
    """Query a v2 collection that carries named dense + BGE-M3 sparse vectors.

    The sparse arm gives exact lexical weight to rare tokens (part numbers,
    model codes) that a dense vector alone smooths away; RRF fuses the two.
    """
    return _qdrant.query_points(
        collection_name=col_name,
        prefetch=[
            models.Prefetch(query=vector, using="dense", limit=limit * 2, filter=qf),
            models.Prefetch(query=sparse, using="sparse", limit=limit * 2, filter=qf),
        ],
        query=models.FusionQuery(fusion=models.Fusion.RRF),
        limit=limit,
        with_vectors=["dense"],
    )


_LEXICAL_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-/]*[A-Za-z0-9]|[A-Za-z0-9]")


def _lexical_code_tokens(query_text: str | None) -> list[str]:
    """Part-number-like tokens: letters and digits together (UL94, V-0, M8, J1772)."""
    tokens: list[str] = []
    for token in _LEXICAL_TOKEN_RE.findall(query_text or ""):
        if re.search(r"[A-Za-z]", token) and re.search(r"\d", token) and token not in tokens:
            tokens.append(token)
    return tokens


def _lexical_match_texts(query_text: str | None) -> list[str]:
    """Texts for the full-text arms of the hybrid search.

    ``MatchText`` matches only points that contain every word.  The whole query
    therefore matches something only for short keyword queries (7% of real
    queries, 2026-12); a sentence such as "UL94 V-0 전선도 만족해야 하나요"
    matches nothing, so its part numbers never reached the lexical arm.  The
    code tokens get an arm of their own.
    """
    if not query_text:
        return []
    texts = [query_text]
    codes = " ".join(_lexical_code_tokens(query_text))
    if codes and codes != query_text:
        texts.append(codes)
    return texts


# 숫자에 단위가 붙은 토큰(3D, 12V, 600V, 10mm, 80kW)은 부품 번호가 아니다.  "3D프린터"처럼
# 흔해서, 이런 토큰으로 코사인 하한을 풀면 관련 없는 글이 후보 풀을 채운다.  전문 검색
# arm 에는 그대로 쓰고 하한 예외에서만 뺀다.
_MEASUREMENT_TOKEN_RE = re.compile(
    r"\d+(?:\.\d+)?(?:d|v|kv|mv|w|kw|a|ma|mm|cm|m|km|kg|g|hz|khz|nm|cc|l|ah|mah|bar|psi|rpm|db|dbc|s|ms|h|t)",
    re.IGNORECASE,
)


def _floor_exempt_tokens(query_text: str | None) -> list[str]:
    """Part numbers whose presence lets a hit skip the cosine floor."""
    return [
        token
        for token in _lexical_code_tokens(query_text)
        if not _MEASUREMENT_TOKEN_RE.fullmatch(token)
    ]


def _contains_code_token(content: str, token: str) -> bool:
    """Whole-token match, so "M8" does not match "M80" or a run of base64."""
    return re.search(
        rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])", content, re.IGNORECASE
    ) is not None


_ENCODED_TOKEN_RE = re.compile(r"[A-Za-z0-9+/=]{8,}")


def _looks_encoded(content: str) -> bool:
    """True for chunks that are mostly base64, e.g. an image pasted into a post.

    Base64 tokens mix upper case, lower case and digits; part numbers
    (KLS7275H, QS165) and English words do not.  On 2026-12-11 the only Q&A
    chunks above 30% were the 194 chunks of post 7211 (an inline image), and
    every other chunk in every collection was below 10%.
    """
    tokens = content.split()
    total = sum(len(token) for token in tokens)
    if not total:
        return False
    encoded = sum(
        len(token)
        for token in tokens
        if _ENCODED_TOKEN_RE.fullmatch(token)
        and re.search(r"[a-z]", token)
        and re.search(r"[A-Z]", token)
        and re.search(r"\d", token)
    )
    return encoded / total >= 0.3


QNA_CONTINUATION_PREFIX = "[답변] (앞 조각에서 이어짐)\n"


def _answered_qna_posts(col_name: str, points: list) -> set:
    """Posts whose later chunks in ``points`` are answer text.

    The chunker puts "[질문] … [답변]" at the head of a post's first chunk and
    splits a long answer into further chunks that carry no marker.  Without
    the marker those chunks look like an unanswered question and were dropped:
    297 chunks of 71 answered posts on 2026-12-11.  ``has_answer`` says it
    directly, but the live collection predates that field, so the first chunk
    of each such post is fetched by its point id and checked for the marker.
    """
    answered: set = set()
    unknown: set = set()
    for point in points:
        payload = point.payload or {}
        post_id = payload.get("id")
        if post_id is None or not payload.get("chunk_index"):
            continue
        if "[답변]" in (payload.get("content") or ""):
            continue
        if payload.get("has_answer") is True:
            answered.add(post_id)
        elif "has_answer" not in payload:
            unknown.add(post_id)
    if not unknown:
        return answered
    try:
        firsts = _qdrant.retrieve(
            collection_name=col_name,
            ids=[point_id(post_id, 0) for post_id in sorted(unknown, key=str)],
            with_payload=["id", "content"],
            with_vectors=False,
        )
    except Exception as exc:
        logger.warning("Q&A first-chunk lookup failed for '%s': %s", col_name, exc)
        return answered
    for first in firsts:
        payload = first.payload or {}
        if "[답변]" in (payload.get("content") or ""):
            answered.add(payload.get("id"))
    return answered


def _search_collection(
    vector: list[float],
    col_name: str,
    limit: int,
    min_score: float,
    qf: models.Filter | None,
    query_text: str | None = None,
    sparse: models.SparseVector | None = None,
    error_sink: dict[str, str] | None = None,
) -> list[dict]:
    """Search a single Qdrant collection and return formatted hits."""
    degraded_to_dense = False
    try:
        if sparse is not None:
            results = _search_sparse_collection(vector, col_name, limit, qf, sparse)
        elif query_text is not None:
            # Hybrid search: dense + dense restricted to full-text matches, fused with RRF
            prefetch = [models.Prefetch(query=vector, limit=limit * 2, filter=qf)]
            for match_text in _lexical_match_texts(query_text):
                text_conditions = [
                    models.FieldCondition(key="content", match=models.MatchText(text=match_text))
                ]
                if qf is not None:
                    text_conditions.extend(qf.must or [])
                prefetch.append(
                    models.Prefetch(
                        query=vector,
                        limit=limit * 2,
                        filter=models.Filter(must=text_conditions),
                    )
                )
            results = _qdrant.query_points(
                collection_name=col_name,
                prefetch=prefetch,
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=limit,
                with_vectors=True,
            )
        else:
            results = _qdrant.query_points(
                collection_name=col_name,
                query=vector,
                limit=limit,
                query_filter=qf,
            )
    except Exception as e:
        if sparse is not None:
            logger.error("Sparse hybrid search failed for '%s': %s", col_name, e)
            if error_sink is not None:
                error_sink[col_name] = f"sparse search failed: {e}"
            return []
        if query_text is not None:
            # Fallback to dense-only search if hybrid fails (e.g., no text index)
            logger.warning("Hybrid search failed for '%s', falling back to dense: %s", col_name, e)
            try:
                results = _qdrant.query_points(
                    collection_name=col_name,
                    query=vector,
                    limit=limit,
                    query_filter=qf,
                )
            except Exception as e2:
                logger.error("Dense search also failed for '%s': %s", col_name, e2)
                if error_sink is not None:
                    error_sink[col_name] = f"hybrid and dense search failed: {e2}"
                return []
            degraded_to_dense = True
            if error_sink is not None:
                error_sink[col_name] = f"hybrid search degraded to dense: {e}"
        else:
            logger.error("Qdrant query failed for '%s': %s", col_name, e)
            if error_sink is not None:
                error_sink[col_name] = f"dense search failed: {e}"
            return []

    # For hybrid (RRF) results, compute actual cosine similarity from returned vectors.
    # RRF scores are rank-based (not similarity-based) and misleading for thresholds/display.
    # 폴백한 dense 결과의 점수는 이미 코사인이다.  hybrid 로 취급하면 하한이 통째로 꺼진다.
    is_hybrid = (query_text is not None or sparse is not None) and not degraded_to_dense
    use_cosine = False
    if is_hybrid and results.points:
        _v0 = getattr(results.points[0], 'vector', None)
        if isinstance(_v0, dict):
            _v0 = _v0.get('dense')
        if _v0 is not None:
            use_cosine = True
            q_vec = np.asarray(vector, dtype=np.float32)
            q_norm = float(np.linalg.norm(q_vec))

    # 질문에 든 부품 번호가 모두 들어 있는 문서는 코사인이 낮아도 남긴다.  문장 질문은
    # 임베딩이 문장 전체의 뜻을 따라가서 "UL94 V-0 써도 되나요?" 와 UL94 를 다룬 글의
    # 코사인이 0.5 아래로 나오는 일이 많다.  재순위 모델이 후보 전체를 다시 본다.
    code_tokens = _floor_exempt_tokens(query_text) if query_text else []
    is_qna = col_name == COLLECTIONS.get("qna")
    answered_posts = _answered_qna_posts(col_name, results.points) if is_qna else set()

    hits = []
    for hit in results.points:
        hit_vec = hit.vector
        if isinstance(hit_vec, dict):          # v2 컬렉션은 named vector
            hit_vec = hit_vec.get("dense")
        if use_cosine and hit_vec is not None:
            d_vec = np.asarray(hit_vec, dtype=np.float32)
            d_norm = float(np.linalg.norm(d_vec))
            score = float(np.dot(q_vec, d_vec) / (q_norm * d_norm)) if q_norm > 0 and d_norm > 0 else 0.0
        else:
            score = hit.score

        payload = hit.payload or {}
        content = payload.get("content", "") or payload.get("chunk_text", "")
        if _looks_encoded(content):
            continue
        lexical_match = bool(code_tokens) and all(
            _contains_code_token(content, token) for token in code_tokens
        )

        # Skip min_score for raw RRF scores (different scale); apply for cosine/dense scores
        if is_hybrid and not use_cosine:
            pass
        elif score < min_score and not lexical_match:
            continue

        # A sizeable part of the archived Q&A collection contains only the
        # user's question.  Treating that text as an answer was a recurring
        # source of confident hallucinations.  A later chunk of an answered
        # post is answer text without the marker; it gets one so the prompt
        # rule "use only what follows [답변]" covers it.
        if is_qna and "[답변]" not in content:
            if not payload.get("chunk_index") or payload.get("id") not in answered_posts:
                continue
            content = QNA_CONTINUATION_PREFIX + content

        if payload.get("source_type") == "aark":
            # Anonymous community knowledge base: no URL, confidence-graded.
            # Checked before "chapter" since this payload also carries one.
            label = "AARK"
            if payload.get("confidence"):
                label += f"·{payload['confidence']}"
            path = [f"{payload.get('chapter_num', '')}. {payload.get('chapter', '')}".strip(". ")]
            for key in ("section", "topic"):
                if payload.get(key):
                    path.append(payload[key])
            source = f"[{label}] " + " > ".join(p for p in path if p)
            url = ""
        elif payload.get("source_type") == "rules":
            competition = payload.get("competition") or ""
            dt = payload.get("document_type") or ""
            document_type_label = payload.get("document_type_label") or dt
            if document_type_label and dt:
                document_type_label = f"({document_type_label})"
            source_title = payload.get("source_title") or payload.get("source_filename") or payload.get("source_key") or ""
            source = f"[규정{document_type_label}]"
            if competition:
                source += f"/{competition}"
            if source_title:
                source += f" {source_title}"
            url = payload.get("source_url", "")
        elif "title" in payload:
            category = payload.get("category") or ""
            source = f"[{category}] {payload['title']}" if category else payload["title"]
            url = payload.get("url", "")
        else:
            source = ""
            url = ""

        hit_item = {
            "score": score,
            "source": source,
            "url": url,
            "content": content,
            "collection": next((key for key, name in COLLECTIONS.items() if name == col_name), col_name),
            "source_key": str(
                payload.get("source_key")
                or payload.get("url")
                or payload.get("source_file")
                or payload.get("id")
                or source
            ),
        }
        if "id" in payload:
            hit_item["post_id"] = payload["id"]
        # 익명 채팅 출처는 URL이 없다. 발언 날짜와 신뢰도가 유일한 검증 단서이므로
        # 클라이언트까지 내려보내 출처 항목에 표시한다.
        if payload.get("confidence"):
            hit_item["confidence"] = payload["confidence"]
        if payload.get("dates"):
            hit_item["dates"] = payload["dates"]
        if payload.get("section"):
            hit_item["section"] = payload["section"]
        if payload.get("chapter"):
            hit_item["chapter"] = payload["chapter"]
        if payload.get("source_type"):
            hit_item["source_type"] = payload["source_type"]
        if payload.get("source_title"):
            hit_item["source_title"] = payload["source_title"]
        if payload.get("source_filename"):
            hit_item["source_filename"] = payload["source_filename"]
        if payload.get("source_file"):
            hit_item["source_file"] = payload["source_file"]
        if payload.get("source_url"):
            hit_item["source_url"] = payload["source_url"]
        if payload.get("source_post_id"):
            hit_item["source_post_id"] = payload["source_post_id"]
        if payload.get("source_version"):
            hit_item["source_version"] = payload["source_version"]
        if payload.get("competition"):
            hit_item["competition"] = payload["competition"]
        if payload.get("document_type"):
            hit_item["document_type"] = payload["document_type"]
        if payload.get("year"):
            hit_item["year"] = str(payload["year"])
        if payload.get("document_type_label"):
            hit_item["document_type_label"] = payload["document_type_label"]
        if payload.get("category"):
            hit_item["category"] = payload["category"]
        # Q&A 답변은 작성 당시 규정 기준이다.  게시판은 2025-02-23 이후 글이 없어서
        # 연도를 모르면 지난 규정의 해석을 현재 규정처럼 인용하게 된다.
        if lexical_match:
            hit_item["lexical_match"] = True
        if hit_item["collection"] == "qna" and payload.get("date"):
            hit_item["date"] = str(payload["date"])
        hits.append(hit_item)

    hits.sort(key=lambda x: x["score"], reverse=True)
    return hits


def search_with_metadata(
    query: str,
    limit: int = 7,
    min_score: float = 0.0,
    collections: list[str] | None = None,
    category: str | None = None,
    confidence: list[str] | None = None,
    min_per_collection: int = 0,
) -> tuple[list[dict], dict[str, Any]]:
    """Search a broad candidate pool and return results plus failure metadata.

    ``min_per_collection`` remains in the public signature for older callers,
    but is intentionally not enforced.  A low-relevance collection no longer
    receives a guaranteed context slot.
    """
    # ``confidence`` is retained only for backward-compatible callers. AARK
    # retrieval always searches every confidence level.
    requested_confidence = confidence or []
    del min_per_collection
    available_collections = _get_available_collections()
    valid_keys = [
        key
        for key in expand_collection_keys(collections, available_collections)
        if key in COLLECTIONS
    ]
    collection_names = [COLLECTIONS[key] for key in valid_keys]

    search_query = _normalize_rule_query(query)
    detected_competition = _detect_competition(search_query) or _detect_competition(query)
    filtered_competition = _effective_rules_competition(detected_competition, valid_keys)
    detected_document_type = _infer_document_type_from_query(search_query)
    filtered_document_type = _effective_rules_document_type(
        detected_document_type,
        valid_keys,
        filtered_competition,
        search_query,
    )
    metadata: dict[str, Any] = {
        "status": "ok",
        "requested_collections": valid_keys,
        "failed_collections": {},
        "query_hints": {
            "competition": detected_competition,
            "competition_filter": filtered_competition,
            "document_type": detected_document_type,
            "document_type_filter": filtered_document_type,
        },
    }
    if not collection_names:
        metadata["status"] = "failed"
        metadata["failed_collections"] = {"request": "no valid collection selected"}
        return [], metadata

    candidate_limit = max(limit * 4, 24)
    cache_key = hashlib.sha256(
        f"{search_query}|{candidate_limit}|{min_score}|{','.join(sorted(valid_keys))}|{category}|{','.join(sorted(requested_confidence))}".encode()
    ).hexdigest()
    now = time.monotonic()
    cached = _search_cache.get(cache_key)
    if cached and (now - cached[0]) < _CACHE_TTL:
        return cached[1][:candidate_limit], dict(cached[2])

    try:
        vector = _model.encode(search_query).tolist()
    except Exception as exc:
        metadata["status"] = "failed"
        metadata["failed_collections"] = {"embedding": str(exc)[:500]}
        logger.exception("Query embedding failed")
        return [], metadata

    category_filter = None
    if category:
        category_filter = models.Filter(
            must=[models.FieldCondition(key="category", match=models.MatchValue(value=category))]
        )

    collection_filters = {
        COLLECTIONS.get("qna"): category_filter,
        COLLECTIONS.get("kb"): None,
    }
    rules_filter = _build_rules_filter(filtered_competition, filtered_document_type)
    if rules_filter:
        for collection_name in collection_names:
            if collection_name not in RULE_COLLECTION_NAMES:
                continue
            collection_filters[collection_name] = _merge_filters(
                collection_filters.get(collection_name),
                rules_filter,
            )

    per_collection: dict[str, list[dict]] = {}
    failures: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=len(collection_names)) as executor:
        futures = {
            executor.submit(
                _search_collection,
                vector,
                col_name,
                candidate_limit,
                min_score,
                collection_filters.get(col_name),
                search_query,
                None,
                failures,
            ): col_name
            for col_name in collection_names
        }
        for future in as_completed(futures):
            col_name = futures[future]
            try:
                per_collection[col_name] = future.result()
            except Exception as exc:
                failures[col_name] = str(exc)[:500]
                per_collection[col_name] = []

    output = [item for hits in per_collection.values() for item in hits]
    adjusted_output: list[dict] = []
    for item in output:
        if item.get("source_type") == "rules":
            item["lexical_boost"] = _compute_rule_query_boost(search_query, item)
            item["score"] += item["lexical_boost"] * 0.2
        aark_penalty = _aark_evidence_penalty(item)
        if aark_penalty:
            item["score"] -= aark_penalty * 0.04
            if item["score"] < min_score and not item.get("lexical_match"):
                continue
        adjusted_output.append(item)
    output = sorted(adjusted_output, key=lambda item: item["score"], reverse=True)

    # Deduplicate over the complete candidate pool, then backfill until the
    # reranker pool is full.  This avoids returning fewer documents merely
    # because the first few candidates were duplicates.
    seen_posts: dict[object, int] = {}
    seen_sections: dict[tuple[str, str, str], int] = {}
    deduped: list[dict] = []
    for item in output:
        pid = item.get("post_id")
        if pid is not None:
            count = seen_posts.get(pid, 0)
            if count >= MAX_CHUNKS_PER_POST:
                continue
            seen_posts[pid] = count + 1
        stable_section = (
            item.get("source_key", ""),
            item.get("chapter", ""),
            item.get("section", ""),
        )
        if any(stable_section):
            count = seen_sections.get(stable_section, 0)
            if count >= MAX_CHUNKS_PER_SECTION:
                continue
            seen_sections[stable_section] = count + 1
        deduped.append(item)
    deduped = _balance_candidate_pool(deduped, candidate_limit)

    metadata["failed_collections"] = {
        next((key for key, name in COLLECTIONS.items() if name == collection), collection): error
        for collection, error in failures.items()
    }
    if failures:
        metadata["status"] = "failed" if not output and len(failures) == len(collection_names) else "partial"
    metadata["candidate_count"] = len(deduped)
    metadata["candidate_counts"] = _candidate_counts(deduped)

    if metadata["status"] == "ok":
        if len(_search_cache) >= _CACHE_MAX:
            oldest_key = min(_search_cache, key=lambda key: _search_cache[key][0])
            del _search_cache[oldest_key]
        _search_cache[cache_key] = (now, deduped, metadata)
    return deduped, metadata


def search(
    query: str,
    limit: int = 7,
    min_score: float = 0.0,
    collections: list[str] | None = None,
    category: str | None = None,
    confidence: list[str] | None = None,
    min_per_collection: int = 0,
) -> list[dict]:
    """Backward-compatible search API used by MCP and local tooling."""
    hits, _ = search_with_metadata(
        query, limit, min_score, collections, category, confidence, min_per_collection
    )
    return hits[:limit]


def _rule_years(sources: list[dict]) -> set[str]:
    return {
        str(source["year"])
        for source in sources
        if source.get("source_type") == "rules" and source.get("year")
    }


async def _judge_rule_change(query: str, search_query: str | None = None) -> bool:
    """Ask the utility model whether the question asks how the rules changed between years.

    False when the call fails: the question is then answered the usual way.
    """
    question = f"질문: {query}"
    if search_query and search_query != query:
        question += f"\n(대화 맥락을 반영한 검색어: {search_query})"
    prompt = f"""다음 질문이 대회 규정이 연도(판)에 따라 어떻게 달라졌는지, 즉 새로 생기거나 바뀌거나 없어진 내용을 묻는지 판단하세요.
한 해의 규정 내용을 묻는 질문, 차량 설계나 부품을 바꿔도 되는지 묻는 질문, 종목끼리 규정을 비교하는 질문은 해당하지 않습니다.
JSON으로만 답하세요: {{"compares_years": true}} 또는 {{"compares_years": false}}

{question}"""
    text = await _generate_utility(
        "Year-comparison check",
        prompt,
        max_output_tokens=RULE_CHANGE_MAX_OUTPUT_TOKENS,
        thinking_level=REWRITE_THINKING_LEVEL,
        timeout_s=RULE_CHANGE_TIMEOUT_S,
        response_mime_type="application/json",
    )
    if text is None:
        return False
    try:
        answer = json.loads(text)
    except json.JSONDecodeError as exc:
        logger.warning("Year-comparison check returned unparsable JSON: %s", exc)
        return False
    return isinstance(answer, dict) and answer.get("compares_years") is True


def _question_needs_clarification(query: str) -> bool:
    normalized = re.sub(r"\s+", " ", query.strip())
    if len(normalized) < 4:
        return True
    return bool(
        re.fullmatch(
            r"(이거|저거|그거|이것|저것|그것)?\s*(어때|뭐야|가능해|알려줘|설명해줘)[?？ ]*",
            normalized,
            re.IGNORECASE,
        )
    )


def _build_prompt(
    query: str,
    sources: list[dict],
    search_query: str | None = None,
    retrieval_status: str = "ok",
    compare_rule_years: bool = False,
) -> str:
    """Build the user prompt with search context."""
    if sources:
        context_parts = []
        for i, s in enumerate(sources, 1):
            header = f"[문서 {i}] {s['source']}"
            if s.get("date"):
                header += f" (작성일 {s['date']})"
            if s["url"]:
                header += f"\nURL: {s['url']}"
            context_parts.append(f"{header}\n{s['content']}")

        context = "\n\n---\n\n".join(context_parts)
        prompt = f"다음은 검색된 참고 문서입니다:\n\n{context}\n\n---\n\n"
    else:
        prompt = "질문에 직접 관련된 참고 문서를 찾지 못했습니다. 문서 근거가 필요한 허용 여부·검차 판단은 단정하지 마세요.\n\n"

    if search_query and search_query != query:
        prompt += f"(검색에 사용된 쿼리: {search_query})\n"
    prompt += f"(검색 상태: {retrieval_status})\n"
    source_competitions = {
        normalize_competition_key(str(source.get("competition")))
        for source in sources
        if source.get("competition")
    } - {"other"}
    if not _detect_competition(query) and len(source_competitions) > 1:
        prompt += (
            "(서로 다른 종목의 자료가 검색되었습니다. 이를 하나의 규정처럼 합치지 말고 "
            "종목별 공통점과 차이를 명시하세요. 허용 여부가 달라지면 먼저 종목을 확인하세요.)\n"
        )
    if compare_rule_years:
        prompt += (
            "(규정이 연도에 따라 달라진 점을 묻는 질문입니다. 연도별 규정 문서에서 같은 사항을 다루는 "
            "조항끼리 대조해 새로 생긴 것, 수치·조건이 바뀐 것, 없어진 것을 나눠 쓰고, 항목마다 두 연도의 "
            "조항 번호를 함께 적으세요. 조항 번호·표현·문서 체계만 바뀐 것은 내용 변경과 구분하세요. "
            "`[2028년 도입]`처럼 뒤 연도부터 시행되는 예고 조항은 그 연도의 변경과 따로 적으세요. "
            "근거에는 관련 장 전체가 들어 있으니 질문이 묻는 사항에 해당하는 조항만 비교하세요. "
            "한쪽 연도의 문서에만 있는 내용은 다른 연도의 다른 조항에 있을 수 있으니 '없어졌다', "
            "'새로 생겼다'고 단정하지 말고 비교한 조항에는 없다고 쓰세요. 비교할 연도의 규정 문서가 "
            "검색되지 않았으면 비교할 수 없다고 밝히세요.)\n"
        )
    if _question_needs_clarification(query):
        prompt += "(질문이 불완전합니다. 추측해서 길게 답하지 말고 가장 중요한 확인 질문 하나만 하세요.)\n"
    prompt += f"사용자 질문: {query}"
    return prompt


_FOLLOWUP_PATTERN = re.compile(
    r"(^|\s)(그|이|저)(것|거|규정|부분|경우)|"
    r"^(아니|아니요|그게 아니라|정정|다시)|"
    r"(위에서|방금|앞에서|내가 말한|아까)",
    re.IGNORECASE,
)


def _should_rewrite_query(query: str, history: list[dict] | None) -> bool:
    if not history:
        return False
    normalized = query.strip()
    return bool(_FOLLOWUP_PATTERN.search(normalized) or len(normalized) < 18)


def _preserves_query_identifiers(original: str, rewritten: str) -> bool:
    identifiers = set(re.findall(r"\b(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*[0-9A-Z])[A-Za-z0-9-]{2,}\b", original))
    competition_terms = re.findall(
        r"스마트\s*e\s*모빌리티|e[- ]?formula|e[- ]?포뮬러|포뮬러|formula|바하|baja|전기차|\bev\b",
        original,
        re.IGNORECASE,
    )
    rewritten_lower = rewritten.lower()
    if not all(token.lower() in rewritten_lower for token in identifiers | set(competition_terms)):
        return False

    # Prevent a short, concrete Korean query such as "배기 클램프 일반너트"
    # from being rewritten into a generic phrase such as "KSAE 자작자동차".
    # Whitespace is ignored so "일반너트" and "일반 너트" remain equivalent.
    compact_rewritten = re.sub(r"[^가-힣a-z0-9]", "", rewritten_lower)
    return all(term in compact_rewritten for term in _preserved_korean_terms(original))


_QUERY_PRESERVATION_STOP_WORDS = {
    "관련", "관련된", "관해서", "규정", "규정집", "기준", "내용", "설명",
    "어떤식", "어떤식으로", "어떻게", "해야함", "하면", "가능한지", "가능해",
    "알려줘", "보여줘", "이거", "저거", "그거", "이것", "저것", "그것",
    "아니", "다시", "부분", "경우", "질문",
}
_QUERY_TERM_SUFFIXES = (
    "에서는", "으로는", "이라고", "이라면", "에서", "에게", "으로", "까지",
    "부터", "처럼", "보다", "하고", "이며", "인데", "은", "는", "이", "가",
    "을", "를", "에", "와", "과", "도", "만", "의", "로",
)


def _preserved_korean_terms(value: str) -> set[str]:
    terms: set[str] = set()
    for raw in re.findall(r"[가-힣]{2,}", value or ""):
        term = raw
        for suffix in _QUERY_TERM_SUFFIXES:
            if term.endswith(suffix) and len(term) - len(suffix) >= 2:
                term = term[: -len(suffix)]
                break
        if term not in _QUERY_PRESERVATION_STOP_WORDS and len(term) >= 2:
            terms.add(term)
    return terms


def _contextual_fallback_query(query: str, history: list[dict] | None) -> str | None:
    """Build a deterministic second search path when LLM rewrite is unsafe."""
    for message in reversed(history or []):
        if message.get("role") != "user":
            continue
        previous = str(message.get("content") or "").strip()
        if previous and previous != query.strip():
            return _normalize_rule_query(f"{previous[:240]} {query}")
    return None


async def _rewrite_query(query: str, history: list[dict] | None) -> str | None:
    """Rewrite a follow-up query into a standalone search query using conversation history.

    Returns the rewritten query, or None if rewriting was skipped or failed.
    """
    if not _should_rewrite_query(query, history):
        return None

    # Build condensed history (last 6 messages, assistant truncated to 500 chars)
    history_lines = []
    for msg in history[-6:]:
        role = "사용자" if msg["role"] == "user" else "어시스턴트"
        content = msg["content"]
        if msg["role"] == "assistant" and len(content) > 500:
            content = content[:500] + "..."
        history_lines.append(f"{role}: {content}")

    history_text = "\n".join(history_lines)

    prompt = f"""대화 기록과 후속 질문을 바탕으로, 벡터 검색에 사용할 독립적인 검색 쿼리를 작성하세요.

규칙:
- 대명사(그것, 이것, 그 규정 등)와 생략된 주어를 대화에서 언급된 구체적인 명사로 대체하세요.
- 대화에서 다룬 핵심 주제와 키워드를 반드시 검색 쿼리에 포함하세요.
- 후속 질문이 이미 독립적이라면 그대로 반환하세요.
- 후속 질문이 다른 종목(포뮬러, 바하, EV 등)을 말하면 이전 종목 이름은 넣지 마세요.
- 검색 쿼리는 자연스러운 한국어 문장이나 구(phrase)로 작성하세요. 단어 1~2개로 축약하지 마세요.
- 검색 쿼리 한 줄만 출력하고, 설명이나 부가 텍스트는 추가하지 마세요.

예시:
- 대화: "방화벽이 뭐야?" → 어시스턴트 답변 → 후속: "그 규정에 대해 더 알려줘" → 쿼리: "방화벽 규정 상세 내용"
- 대화: "5인치 휠 사용 가능한지" → 어시스턴트 답변 → 후속: "포뮬러 기준" → 쿼리: "포뮬러 5인치 휠 타이어 사용 규정"

대화 기록:
{history_text}

후속 질문: {query}

검색 쿼리:"""

    text = await _generate_utility(
        "Query rewrite",
        prompt,
        max_output_tokens=REWRITE_MAX_OUTPUT_TOKENS,
        thinking_level=REWRITE_THINKING_LEVEL,
        timeout_s=REWRITE_TIMEOUT_S,
    )
    rewritten = _clean_rewrite(text)
    logger.warning("Query rewrite: '%s' -> '%s'", query, rewritten)
    if rewritten and rewritten != query and _preserves_query_identifiers(query, rewritten):
        return rewritten
    return _contextual_fallback_query(query, history)


_REWRITE_ROLE_LABEL_RE = re.compile(r"^\s*(사용자|어시스턴트|user|assistant|model)\s*:", re.IGNORECASE)


def _clean_rewrite(text: str | None) -> str | None:
    """First line of the rewrite, without a label or quotes.

    A line that starts with a conversation role ("User: 바하는? (") is the
    model echoing the history instead of writing a query.
    """
    if not text:
        return None
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    line = re.sub(r"^(검색\s*쿼리|쿼리)\s*:\s*", "", line)
    line = line.strip().strip("\"'`“”‘’").strip()
    if not line or _REWRITE_ROLE_LABEL_RE.match(line):
        return None
    return line


def _compress_history(history: list[dict]) -> list[dict]:
    """Compress assistant messages by removing URLs, document references, and scores, then truncating."""
    compressed = []
    for msg in history:
        if msg["role"] == "user":
            compressed.append(msg)
            continue

        content = msg["content"]
        content = re.sub(r'https?://\S+', '', content)
        content = re.sub(r'\[문서\s*\d+\]', '', content)
        content = re.sub(r'\(유사도:\s*[\d.]+%?\)', '', content)
        content = re.sub(r'\n{3,}', '\n\n', content).strip()
        if len(content) > 500:
            content = content[:500] + "..."

        compressed.append({"role": msg["role"], "content": content})

    return compressed


def _error_details(e: Exception, provider: str) -> dict[str, Any]:
    """Return a persistable, user-safe provider error."""
    msg = str(e).lower()
    code = "provider_error"
    retryable = True
    if "503" in msg or "unavailable" in msg or "overloaded" in msg:
        code = "unavailable"
        user_message = f"{provider} 서버가 일시적으로 과부하 상태입니다. 잠시 후 다시 시도해주세요."
    elif "429" in msg or "rate" in msg or "quota" in msg or "resource_exhausted" in msg:
        code = "rate_limited"
        user_message = f"{provider} API 요청 한도를 초과했습니다. 잠시 후 다시 시도해주세요."
    elif "401" in msg or "403" in msg or "permission" in msg or "authentication" in msg:
        code = "authentication"
        retryable = False
        user_message = f"{provider} API 인증에 실패했습니다. 관리자에게 문의해주세요."
    elif "404" in msg or "not found" in msg or "no longer available" in msg:
        code = "model_not_found"
        retryable = False
        user_message = f"{provider} 모델을 사용할 수 없어 대체 모델을 확인하고 있습니다."
    elif "timeout" in msg or "deadline" in msg:
        code = "timeout"
        user_message = f"{provider} 서버 응답 시간이 초과되었습니다. 잠시 후 다시 시도해주세요."
    elif "400" in msg or "invalid" in msg:
        code = "invalid_request"
        retryable = False
        user_message = f"{provider} 요청 처리 중 오류가 발생했습니다. 질문을 수정하여 다시 시도해주세요."
    else:
        user_message = f"{provider} 응답 생성 중 오류가 발생했습니다. 잠시 후 다시 시도해주세요."

    return {
        "provider": provider.lower(),
        "code": code,
        "message": str(e)[:1000],
        "user_message": user_message,
        "retryable": retryable,
    }


def _classify_error(e: Exception, provider: str) -> str:
    """Backward-compatible user-facing error classifier."""
    return _error_details(e, provider)["user_message"]


async def _close_stream(stream: Any) -> None:
    aclose = getattr(stream, "aclose", None)
    if aclose is not None:
        with suppress(Exception):
            await aclose()


class _GenerationTimeout(RuntimeError):
    """The model stayed silent past a deadline.

    The message starts with "timeout" so ``_error_details`` reports the
    timeout code and the chain moves to the next model.
    """


# 끝까지 나오지 않은 답은 그대로 두면 완성된 답처럼 보인다.
_FINISH_NOTICE = {"MAX_TOKENS": "답변이 길이 제한에 걸려 여기서 끊겼습니다."}
_FINISH_NOTICE_DEFAULT = "답변 생성이 중간에 중단되었습니다."


async def _stream_gemini(
    contents: list,
    model_key: str,
    fallback_from: str | None = None,
    first_text_timeout_s: float | None = None,
) -> AsyncIterator[str]:
    """Stream Gemini with structured model, error, and usage metadata.

    Uses the SDK's async client so that a deadline can actually cancel the
    request: a thread blocked in the sync iterator could not be interrupted.
    Until the first visible text the model has ``first_text_timeout_s``
    (default ``FIRST_TOKEN_TIMEOUT_S``) in total — thinking happens in that
    time and sends nothing — so a silent model is abandoned while the chain
    can still fall back.  After that each chunk must arrive within
    ``CHUNK_IDLE_TIMEOUT_S``.
    """
    if first_text_timeout_s is None:
        first_text_timeout_s = FIRST_TOKEN_TIMEOUT_S
    model_config = MODEL_CONFIG[model_key]
    input_tokens = 0
    output_tokens = 0
    thinking_tokens = 0
    resolved_model = model_config["model_id"]
    finish_reason = None
    emitted_model = False
    emitted_text = False
    stream = None
    loop = asyncio.get_running_loop()
    first_text_deadline = loop.time() + first_text_timeout_s

    async def within_deadline(make_awaitable):
        if emitted_text:
            budget = CHUNK_IDLE_TIMEOUT_S
            message = f"timeout: no chunk for {CHUNK_IDLE_TIMEOUT_S}s"
        else:
            budget = first_text_deadline - loop.time()
            message = f"timeout: no visible text within {first_text_timeout_s}s"
        if budget <= 0:
            raise _GenerationTimeout(message)
        try:
            return await asyncio.wait_for(make_awaitable(), budget)
        except TimeoutError as exc:
            raise _GenerationTimeout(message) from exc

    try:
        config_kwargs: dict = {
            "system_instruction": SYSTEM_PROMPT,
            "max_output_tokens": ANSWER_MAX_OUTPUT_TOKENS,
            "http_options": types.HttpOptions(timeout=ANSWER_HTTP_TIMEOUT_MS),
        }
        if model_config["thinking_level"]:
            config_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=model_config["thinking_level"]
            )

        stream = await within_deadline(
            lambda: _gemini.aio.models.generate_content_stream(
                model=model_config["model_id"],
                contents=contents,
                config=types.GenerateContentConfig(**config_kwargs),
            )
        )
        iterator = stream.__aiter__()
        while True:
            try:
                chunk = await within_deadline(lambda: anext(iterator))
            except StopAsyncIteration:
                break
            resolved_model = getattr(chunk, "model_version", None) or resolved_model
            if not emitted_model:
                model_data = {
                    "requested_model": fallback_from or model_key,
                    "resolved_model": model_key,
                    "resolved_model_id": resolved_model,
                    "fallback_from": fallback_from,
                }
                yield f"event: model\ndata: {json.dumps(model_data, ensure_ascii=False)}\n\n"
                emitted_model = True
            chunk_text = _gemini_text(chunk)
            if chunk_text:
                emitted_text = True
                data = json.dumps(chunk_text, ensure_ascii=False)
                yield f"event: token\ndata: {data}\n\n"
            if hasattr(chunk, "usage_metadata") and chunk.usage_metadata:
                um = chunk.usage_metadata
                if hasattr(um, "prompt_token_count") and um.prompt_token_count is not None:
                    input_tokens = um.prompt_token_count
                if hasattr(um, "candidates_token_count") and um.candidates_token_count is not None:
                    output_tokens = um.candidates_token_count
                if hasattr(um, "thoughts_token_count") and um.thoughts_token_count is not None:
                    thinking_tokens = um.thoughts_token_count
            finish_reason = _finish_reason_name(chunk) or finish_reason
        if not emitted_text:
            raise RuntimeError(f"model returned no visible text (finish_reason={finish_reason})")
        _set_model_health(model_key, True, resolved_model=resolved_model)
    except Exception as e:
        if isinstance(e, _GenerationTimeout):
            logger.warning("Gemini %s %s", model_key, e)
        else:
            logger.exception("Gemini streaming error: %s", e)
        _set_model_health(model_key, False, error=str(e)[:500])
        error_data = json.dumps(_error_details(e, "Gemini"), ensure_ascii=False)
        # 호출한 쪽은 오류를 받으면 바로 다음 모델로 넘어가고 이 제너레이터를 다시 돌리지
        # 않는다.  멈춘 연결을 그때까지 붙잡지 않도록 먼저 닫는다.
        await _close_stream(stream)
        stream = None
        yield f"event: error\ndata: {error_data}\n\n"
        return
    finally:
        await _close_stream(stream)

    if finish_reason not in _FINISH_OK:
        notice = _FINISH_NOTICE.get(finish_reason, _FINISH_NOTICE_DEFAULT)
        notice_text = f"\n\n---\n*{notice}*"
        yield f"event: token\ndata: {json.dumps(notice_text, ensure_ascii=False)}\n\n"

    usage_data = json.dumps({
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "thinking_tokens": thinking_tokens,
        "resolved_model": model_key,
        "resolved_model_id": resolved_model,
        "finish_reason": finish_reason,
    })
    yield f"event: usage\ndata: {usage_data}\n\n"


async def _stream_anthropic(
    model_key: str,
    model_config: dict,
    query: str,
    sources: list[dict],
    history: list[dict] | None = None,
    search_query: str | None = None,
    compare_rule_years: bool = False,
) -> AsyncIterator[str]:
    """Stream from Anthropic and yield SSE events (token / usage)."""
    user_prompt = _build_prompt(query, sources, search_query, compare_rule_years=compare_rule_years)

    # Build messages in Anthropic format
    messages = []
    for msg in history or []:
        messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": user_prompt})

    input_tokens = 0
    output_tokens = 0
    thinking_tokens = 0
    finish_reason = None
    emitted_text = False

    try:
        model_data = {
            "requested_model": model_key,
            "resolved_model": model_key,
            "resolved_model_id": model_config["model_id"],
            "fallback_from": None,
        }
        yield f"event: model\ndata: {json.dumps(model_data, ensure_ascii=False)}\n\n"
        kwargs: dict = {
            "model": model_config["model_id"],
            "max_tokens": 128000,
            "system": SYSTEM_PROMPT,
            "messages": messages,
        }

        if model_config["thinking_level"]:
            # Use adaptive thinking (recommended for Opus 4.6 / Sonnet 4.6)
            kwargs["thinking"] = {"type": "adaptive"}
            kwargs["output_config"] = {"effort": model_config["thinking_level"]}
            kwargs["temperature"] = 1  # required for extended thinking

        async with _anthropic.messages.stream(**kwargs) as stream:
            async for event in stream:
                if event.type == "content_block_delta":
                    if hasattr(event.delta, "text"):
                        text = event.delta.text
                        if text:
                            emitted_text = True
                            data = json.dumps(text, ensure_ascii=False)
                            yield f"event: token\ndata: {data}\n\n"

            # Get final message for usage
            response = await stream.get_final_message()
            input_tokens = response.usage.input_tokens
            output_tokens = response.usage.output_tokens
            finish_reason = getattr(response, "stop_reason", None)

            # Thinking tokens are included in output_tokens for billing,
            # but may be available separately via usage metadata
            if hasattr(response.usage, "thinking_tokens"):
                thinking_tokens = response.usage.thinking_tokens
            if not emitted_text:
                raise RuntimeError("model returned no visible text")

    except Exception as e:
        logger.exception("Anthropic streaming error: %s", e)
        error_data = json.dumps(_error_details(e, "Claude"), ensure_ascii=False)
        yield f"event: error\ndata: {error_data}\n\n"
        return

    usage_data = json.dumps({
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "thinking_tokens": thinking_tokens,
        "resolved_model": model_key,
        "resolved_model_id": model_config["model_id"],
        "finish_reason": finish_reason,
    })
    yield f"event: usage\ndata: {usage_data}\n\n"


_COMPETITION_PATTERNS = (
    ("smart_e_mobility", re.compile(r"스마트\s*e\s*모빌리티|스마트.{0,5}모빌리티", re.IGNORECASE)),
    ("e_formula", re.compile(r"e[- ]?formula|e[- ]?포뮬러|전기\s*포뮬러", re.IGNORECASE)),
    ("formula", re.compile(r"포뮬러|formula|포뮬라", re.IGNORECASE)),
    ("baja", re.compile(r"바하|baja", re.IGNORECASE)),
    ("ev", re.compile(r"\bev\b|전기차|electric\s+vehicle", re.IGNORECASE)),
)
_RULE_QUERY_NORMALIZERS = (
    (re.compile(r"\b베기(?=\s*(?:클램프|매니폴드|파이프|머플러|시스템|가스|구))", re.IGNORECASE), "배기"),
    (re.compile(r"\b(?:노드\s+락|놀드\s*락|노르드\s*락|nordlock|nord\s+lock)\b", re.IGNORECASE), "노드락"),
    (re.compile(r"\b일반\s*너트\b", re.IGNORECASE), "일반 너트"),
    (re.compile(r"\b체인\s*가드\b", re.IGNORECASE), "체인가드"),
    (re.compile(r"\b방화\s*벽\b", re.IGNORECASE), "방화벽"),
    (re.compile(r"\b경기\s*진행\s*규정\b", re.IGNORECASE), "경기진행규정"),
    (re.compile(r"\b대회\s*운영\s*규정\b", re.IGNORECASE), "대회운영규정"),
    (re.compile(r"\b차량\s*기술\s*규정\b", re.IGNORECASE), "차량기술규정"),
    (re.compile(r"\b심사\s*규정\b", re.IGNORECASE), "심사규정"),
    (re.compile(r"\b안전\s*규정\b", re.IGNORECASE), "안전규정"),
)
_VEHICLE_TECHNICAL_QUERY_RE = re.compile(
    r"방화벽|안전\s*벨트|시트|프레임|롤\s*후프|브레이크|제동|조향|현가|"
    r"타이어|휠|엔진|배기|클램프|체인\s*가드|체인가드|축전지|배터리|"
    r"모터|고전압|페달|연료|섀시|차체|브라켓|\bglvs\b|\bbms\b",
    re.IGNORECASE,
)
_RULE_QUERY_STOP_WORDS = {
    "규정",
    "문서",
    "관련",
    "방법",
    "조건",
    "기준",
    "요건",
    "무엇",
    "어떤",
    "어디",
    "언제",
    "얼마",
    "어떻게",
    "조",
    "조항",
    "항",
    "규정집",
}
_RULE_SECTION_REF_RE = re.compile(r"제\s*(\d+)\s*조")
_RULE_CHAPTER_REF_RE = re.compile(r"제\s*(\d+)\s*장")

_COMPETITION_CATEGORY = {
    "smart_e_mobility": "EV",
    "e_formula": "Formula",
    "formula": "Formula",
    "baja": "Baja",
    "ev": "EV",
}


def _detect_competition(query: str) -> str | None:
    for competition, pattern in _COMPETITION_PATTERNS:
        if pattern.search(query):
            return competition
    return None


def _normalize_rule_query(query: str) -> str:
    text = unicodedata.normalize("NFKC", (query or "").strip())
    if not text:
        return ""
    for pattern, repl in _RULE_QUERY_NORMALIZERS:
        text = pattern.sub(repl, text)
    text = text.replace("\u200b", " ")
    text = re.sub(r"\s+", " ", text).strip()
    if "노드락" in text and not re.search(r"\bnord-lock\b", text, re.IGNORECASE):
        text += " Nord-Lock"
    # Short workshop-style queries frequently omit the actual concern.  Keep
    # the user's words, but append common equivalent terms so both dense and
    # lexical retrieval can reach the way the corpus phrases the same topic.
    if "클램프" in text and ("일반 너트" in text or "노드락" in text) and "풀림 방지" not in text:
        text += " 너트 체결 풀림 방지"
    return text


def _infer_document_type_from_query(query: str) -> str | None:
    if re.search(r"기술\s*부문\s*규정", query, re.IGNORECASE):
        return "other"
    guessed = normalize_document_type(infer_document_type(query))
    if guessed in {"competition-rules", "event-operation", "judging"}:
        return guessed
    if guessed == "safety" and re.search(r"안전\s*규정", query, re.IGNORECASE):
        return guessed
    if _VEHICLE_TECHNICAL_QUERY_RE.search(query):
        return "vehicle-technical"
    return None if guessed == "other" else guessed


def _effective_rules_competition(
    competition: str | None,
    collection_keys: list[str],
) -> str | None:
    """Route aliases to the nearest active rules collection family."""
    if not competition:
        return None
    active = {
        str(meta.get("competition_key"))
        for key in collection_keys
        if (meta := COLLECTION_REGISTRY.get(key)) and meta.get("supports_filters")
    }
    if competition in active:
        return competition
    fallback = {
        "e_formula": "formula",
        "ev": "smart_e_mobility",
    }.get(competition)
    return fallback if fallback in active else competition


def _effective_rules_document_type(
    document_type: str | None,
    collection_keys: list[str],
    competition: str | None,
    query: str,
) -> str | None:
    """Use a document-type hard filter only when that collection exists.

    Query classification knows conceptual types such as ``safety`` and
    ``judging``, but a year's uploaded PDFs may store those rules inside the
    vehicle-technical document.  Applying a nonexistent type as a payload
    filter silently removes every detailed rule result.
    """
    if not document_type:
        return None
    if document_type in {"safety", "judging"}:
        explicit_type = {
            "safety": re.compile(r"안전\s*규정", re.IGNORECASE),
            "judging": re.compile(r"심사\s*규정", re.IGNORECASE),
        }[document_type]
        # A component name such as "안전벨트" is a vehicle-technical topic,
        # not a request to exclude every document except a safety-rule PDF.
        if not explicit_type.search(query):
            return None
    competition_key = normalize_competition_key(competition) if competition else None
    for key in collection_keys:
        meta = COLLECTION_REGISTRY.get(key) or {}
        if not meta.get("supports_filters"):
            continue
        if meta.get("document_type_key") != document_type:
            continue
        source_competition = str(
            meta.get("competition_key")
            or normalize_competition_key(str(meta.get("competition") or ""))
        )
        if competition_key and source_competition not in {competition_key, "other"}:
            continue
        return document_type
    return None


def _extract_rule_terms(query: str) -> set[str]:
    normalized = _normalize_rule_query(query).lower()
    terms = re.findall(r"[가-힣]{2,}|[a-z0-9_\-+]{2,}", normalized)
    return {term for term in terms if term not in _RULE_QUERY_STOP_WORDS}


def _extract_rule_refs(query: str) -> dict[str, set[int]]:
    normalized = _normalize_rule_query(query)
    return {
        "sections": {int(m.group(1)) for m in _RULE_SECTION_REF_RE.finditer(normalized)},
        "chapters": {int(m.group(1)) for m in _RULE_CHAPTER_REF_RE.finditer(normalized)},
    }


def _detect_category(query: str) -> str | None:
    """Detect competition category from query keywords."""
    competition = _detect_competition(query)
    return _COMPETITION_CATEGORY.get(competition)


def _parse_intish(value: Any) -> int | None:
    try:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return int(value)
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _source_matches_competition(
    source: dict,
    competition: str | None,
    alternatives: set[str] | None = None,
) -> bool:
    """Reject only documents that explicitly name a different competition."""
    if not competition:
        return True
    source_competition = source.get("competition")
    if source_competition is None:
        text = f"{source.get('source', '')}\n{source.get('content', '')[:1200]}"
        source_competition = _detect_competition(text)
    source_competition_key = (
        normalize_competition_key(source_competition) if source_competition else None
    )
    allowed = {competition, *(alternatives or set())}
    return source_competition_key is None or source_competition_key == "other" or source_competition_key in allowed


def _build_rules_filter(competition: str | None, document_type: str | None) -> models.Filter | None:
    conditions: list[Any] = []
    if competition:
        normalized_competition = normalize_competition_key(competition)
        if normalized_competition == "other":
            competition_match: Any = models.MatchValue(value="other")
        else:
            competition_match = models.MatchAny(any=[normalized_competition, "other"])
        conditions.append(
            models.FieldCondition(
                key="competition",
                match=competition_match,
            )
        )
    if document_type:
        conditions.append(models.FieldCondition(key="document_type", match=models.MatchValue(value=document_type)))
    if not conditions:
        return None
    return models.Filter(must=conditions)


def _merge_filters(base: models.Filter | None, extra: models.Filter | None) -> models.Filter | None:
    if base is None:
        return extra
    if extra is None:
        return base

    must = list(base.must or [])
    must.extend(extra.must or [])
    return models.Filter(must=must)


def _compute_rule_query_boost(query: str, source: dict) -> float:
    boost = 0.0
    normalized_query = _normalize_rule_query(query)
    query_terms = _extract_rule_terms(normalized_query)
    refs = _extract_rule_refs(normalized_query)
    competition_hint = _detect_competition(normalized_query)
    document_type_hint = _infer_document_type_from_query(normalized_query)

    source_competition = source.get("competition")
    source_document_type = normalize_document_type(source.get("document_type"))

    if competition_hint:
        if source_competition == competition_hint:
            boost += 0.18
        elif source_competition:
            boost -= 0.08

    if document_type_hint:
        if source_document_type == document_type_hint:
            boost += 0.14
        elif source_document_type and source_document_type != document_type_hint:
            boost -= 0.04

    source_section_num = _parse_intish(source.get("section_num"))
    if source_section_num is not None and source_section_num in refs["sections"]:
        boost += 0.20

    source_chapter_num = _parse_intish(source.get("chapter_num"))
    if source_chapter_num is not None and source_chapter_num in refs["chapters"]:
        boost += 0.12

    searchable = f"{source.get('source_title', '')} {source.get('source_filename', '')} {source.get('section', '')} {source.get('chapter', '')} {source.get('document_type_label', '')} {source.get('competition', '')}".lower()
    matched = sum(1 for term in query_terms if term in searchable)
    boost += min(0.35, matched * 0.06)

    return boost


def _rerank_excerpt(source: dict) -> str:
    content = source.get("content", "")
    if "[답변]" in content:
        question, answer = content.split("[답변]", 1)
        return f"{question[:300]}\n[답변]{answer[:900]}"
    return content[:1000]


def _is_aark(source: dict) -> bool:
    return source.get("source_type") == "aark" or source.get("collection") == "kb"


def _unanswered_aark(source: dict) -> bool:
    """An AARK item that repeats a question without an answer."""
    return _is_aark(source) and (
        str(source.get("confidence") or "") == "미해결" or "답변 없음" in str(source.get("content") or "")
    )


def _aark_evidence_penalty(source: dict) -> float:
    """Return a penalty while keeping every AARK confidence searchable."""
    if not _is_aark(source):
        return 0.0
    if _unanswered_aark(source):
        return 2.0
    if str(source.get("confidence") or "") == "단일제보":
        return 0.5
    return 0.0


def _vector_then_rerank(scored: list[dict], limit: int) -> list[dict]:
    """The vector order's top RERANK_VECTOR_KEEP, then the reranker's best of the rest.

    ``scored`` is in vector order and carries ``rerank_score``.  Unanswered
    AARK items do not get a fixed place.  The result is in rerank order.
    """
    position = {id(item): index for index, item in enumerate(scored)}
    kept = [item for item in scored if not _unanswered_aark(item)][: min(RERANK_VECTOR_KEEP, limit)]
    taken = {id(item) for item in kept}
    rest = sorted(
        (item for item in scored if id(item) not in taken and item["rerank_score"] >= RERANK_MIN_SCORE),
        key=lambda item: (-item["rerank_score"], position[id(item)]),
    )
    for item in rest[: max(0, limit - len(kept))]:
        kept.append(item)
        taken.add(id(item))
    for item in scored:
        if len(kept) >= min(RERANK_MIN_KEEP, limit):
            break
        if id(item) not in taken:
            kept.append(item)
            taken.add(id(item))
    return sorted(kept, key=lambda item: (-item["rerank_score"], position[id(item)]))


def _candidate_source_group(source: dict) -> str:
    collection = str(source.get("collection") or "")
    source_type = str(source.get("source_type") or "")
    if collection == "qna":
        return "qna"
    if collection == "kb" or source_type == "aark":
        return "aark"
    if collection.startswith("rules-") or source_type == "rules":
        return "rules"
    return "other"


def _candidate_counts(sources: list[dict]) -> dict[str, int]:
    return {
        group: sum(1 for source in sources if _candidate_source_group(source) == group)
        for group in ("rules", "qna", "aark", "other")
    }


def _balance_candidate_pool(sources: list[dict], limit: int) -> list[dict]:
    """Cap a dominant source without guaranteeing slots to weak sources."""
    if len(sources) <= limit:
        return sources
    groups = {_candidate_source_group(source) for source in sources}
    if len(groups) <= 1:
        return sources[:limit]
    per_group_cap = max(8, (limit + 1) // 2)
    counts: dict[str, int] = {}
    selected: list[dict] = []
    for source in sources:
        if len(selected) >= limit:
            break
        group = _candidate_source_group(source)
        if counts.get(group, 0) >= per_group_cap:
            continue
        selected.append(source)
        counts[group] = counts.get(group, 0) + 1
    return selected


def _with_each_rule_year(scored: list[dict], kept: list[dict], limit: int) -> list[dict]:
    """Keep the best-scored rule hit of every year among the candidates.

    A question about what changed in 2027 does not ask about 2026, so the
    reranker scored every 2026 clause below the floor and the answer had
    nothing to compare against.  ``scored`` is in rerank order.
    """
    present = {item.get("year") for item in kept if _candidate_source_group(item) == "rules"}
    extra: list[dict] = []
    for item in scored:
        year = item.get("year")
        if _candidate_source_group(item) != "rules" or not year or year in present:
            continue
        extra.append(item)
        present.add(year)
    if not extra:
        return kept
    return kept[: max(0, limit - len(extra))] + extra


def _join_section_chunks(contents: list[str]) -> str:
    """Join the chunks of one section, dropping the heading lines each chunk repeats."""
    if not contents:
        return ""
    head = contents[0].splitlines()
    parts = [contents[0]]
    for content in contents[1:]:
        lines = content.splitlines()
        repeated = 0
        while repeated < min(len(lines), len(head)) and lines[repeated] == head[repeated]:
            repeated += 1
        parts.append("\n".join(lines[repeated:]))
    return "\n".join(part for part in parts if part)


def _rule_section(source: dict) -> str:
    """The whole section ``source`` belongs to, its chunks joined in order."""
    collection = COLLECTIONS.get(source["collection"], source["collection"])
    points = _qdrant.retrieve(
        collection_name=collection,
        ids=[point_id(source["post_id"], index) for index in range(RULE_SECTION_MAX_CHUNKS)],
        with_payload=["chunk_index", "content"],
        with_vectors=False,
    )
    payloads = sorted((point.payload or {} for point in points), key=lambda item: item.get("chunk_index", 0))
    if len(payloads) >= RULE_SECTION_MAX_CHUNKS:
        logger.warning("Rule section %s may be cut at %d chunks", source["post_id"], RULE_SECTION_MAX_CHUNKS)
    return _join_section_chunks([str(item.get("content") or "") for item in payloads])


def _rule_counterpart(anchor_section: str, year: str, collections: list[str]) -> dict | None:
    """The chunk of ``year`` closest to the anchor's whole section.

    The question names what changed, not what the earlier rule said, so the
    reranker's pick of the earlier year wavered between runs (2026 제65조 축전지
    박스 one time, 제67조 정비 및 충전 the next).  The same subject a year apart
    reads alike, but one chunk is not enough: the first chunk of 2027 EF 5.5
    found 2026 제46조 구성요소, while the whole section finds 제65조.
    """
    vector = _model.encode(anchor_section).tolist()
    best: dict | None = None
    for collection in collections:
        for hit in _search_collection(vector, collection, 1, 0.0, None):
            if hit.get("year") == year and hit.get("post_id") is not None:
                if best is None or hit["score"] > best["score"]:
                    best = hit
    return best


def _natural_key(value: Any) -> list[tuple[int, Any]]:
    """Sort key that puts EF 5.10 after EF 5.9 and 제9조 before 제10조."""
    return [(0, int(part)) if part.isdigit() else (1, part) for part in re.split(r"(\d+)", str(value or ""))]


def _rule_chapter(collection_key: str, chapter: str) -> list | None:
    """Every chunk of ``chapter`` in a rule collection, with its vector.

    None when the chapter has more than RULE_CHAPTER_MAX_CHUNKS chunks.
    """
    collection = COLLECTIONS.get(collection_key, collection_key)
    in_chapter = models.Filter(must=[models.FieldCondition(key="chapter", match=models.MatchValue(value=chapter))])
    points: list = []
    offset = None
    while True:
        batch, offset = _qdrant.scroll(
            collection_name=collection,
            scroll_filter=in_chapter,
            limit=RULE_CHAPTER_MAX_CHUNKS + 1,
            offset=offset,
            with_payload=["id", "section_num", "chunk_index", "content"],
            with_vectors=True,
        )
        points.extend(batch)
        if len(points) > RULE_CHAPTER_MAX_CHUNKS:
            logger.warning("Rule chapter %s has more than %d chunks", chapter, RULE_CHAPTER_MAX_CHUNKS)
            return None
        if offset is None:
            return points


def _chapter_text(points: list) -> str:
    """The chapter's sections in rulebook order, each joined from its chunks."""
    sections: dict[Any, list[dict]] = {}
    for point in points:
        payload = point.payload or {}
        sections.setdefault(payload.get("id"), []).append(payload)
    ordered = sorted(
        sections.values(),
        key=lambda chunks: (_natural_key(chunks[0].get("section_num")), _natural_key(chunks[0].get("id"))),
    )
    return "\n\n".join(
        _join_section_chunks([
            str(chunk.get("content") or "")
            for chunk in sorted(chunks, key=lambda item: item.get("chunk_index", 0))
        ])
        for chunks in ordered
    )


def _point_vector(point) -> list[float] | None:
    vector = point.vector
    if isinstance(vector, dict):
        vector = vector.get("dense")
    return vector


def _moved_rule_chunks(points: list, chapter: str, collections: list[str]) -> list[dict]:
    """Chunks outside ``chapter`` of another year that closely match a chunk of ``points``.

    ``points`` is one year's chapter; ``chapter`` and ``collections`` are the
    other year's.  A clause that moved to another chapter would otherwise be
    reported as removed.
    """
    outside = models.Filter(must_not=[models.FieldCondition(key="chapter", match=models.MatchValue(value=chapter))])
    jobs = [
        (vector, collection)
        for vector in (_point_vector(point) for point in points)
        if vector is not None
        for collection in collections
    ]
    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as executor:
        results = list(executor.map(lambda job: _search_collection(job[0], job[1], 1, RULE_MOVED_MIN_SCORE, outside), jobs))
    best: dict[tuple, dict] = {}
    for hits in results:
        for hit in hits:
            key = (hit.get("collection"), hit.get("post_id"), hit.get("content"))
            if hit.get("score", 0) >= RULE_MOVED_MIN_SCORE and (key not in best or hit["score"] > best[key]["score"]):
                best[key] = hit
    return sorted(best.values(), key=lambda hit: hit["score"], reverse=True)[:RULE_MOVED_MAX_CHUNKS]


def _expand_rule_chapters(sources: list[dict]) -> list[dict]:
    """Put the same chapter of every rule year into the evidence, whole.

    Only for a question about changes between years, and only when the
    sources hold rules of two or more years.  The anchor is the rule section
    whose hits add up to the highest rerank score: one chunk's rank is not
    enough, since Flash-Lite gave 2027 CF 5.2 하이브리드 저장 컨테이너 the same 8
    as each of two EF 5.5 축전지 chunks for a question about 축전지 박스.  Every
    other year is represented by its section closest to the anchor's section
    (``_rule_counterpart``), searched in the collections that year's hits
    came from.  Each year then contributes the whole chapter of its section;
    a section whose chapter is unknown, too long or not fetched contributes
    itself.  With only part of the evidence the answer called a clause that
    was merely not retrieved new or removed.  Chunks of another chapter of
    the other year that closely match a chunk of a year's chapter are added
    too (``_moved_rule_chunks``).

    The anchor year's evidence takes the place of the anchor's first chunk,
    another year's that of the year's first rule hit; other chunks of an
    expanded chapter or section are dropped.
    """
    rules = [
        source
        for source in sources
        if _candidate_source_group(source) == "rules" and source.get("year") and source.get("post_id") is not None
    ]
    firsts: dict[str, dict] = {}
    weights: dict[tuple, float] = {}
    for source in rules:
        firsts.setdefault(source["year"], source)
        key = (source.get("collection"), source["post_id"])
        weights[key] = weights.get(key, 0.0) + float(source.get("rerank_score", 1.0))
    if len(firsts) < 2:
        return sources

    # max() keeps the first of equal weights, i.e. the better-ranked section.
    anchor_key = max(weights, key=lambda key: weights[key])
    anchor = next(source for source in rules if (source.get("collection"), source["post_id"]) == anchor_key)
    try:
        anchor_section = _rule_section(anchor)
    except Exception as exc:
        logger.warning("Fetching rule section %s failed: %s", anchor["post_id"], exc)
        return sources
    if not anchor_section:
        return sources

    year_collections = {
        year: sorted({
            COLLECTIONS.get(source["collection"], source["collection"])
            for source in sources
            if _candidate_source_group(source) == "rules" and source.get("year") == year
        })
        for year in firsts
    }
    picks: dict[str, tuple[dict, dict]] = {anchor["year"]: (anchor, anchor)}
    for year, first in firsts.items():
        if year == anchor["year"]:
            continue
        try:
            target = _rule_counterpart(anchor_section, year, year_collections[year]) or first
        except Exception as exc:
            logger.warning("Finding the %s counterpart of %s failed: %s", year, anchor["post_id"], exc)
            target = first
        picks[year] = (first, target)

    # year -> (the source it replaces, the source it is, its content, its chapter, the chapter's points)
    evidence: dict[str, tuple[dict, dict, str, str | None, list | None]] = {}
    for year, (slot, target) in picks.items():
        chapter = target.get("chapter")
        points = None
        if chapter:
            try:
                points = _rule_chapter(target["collection"], chapter)
            except Exception as exc:
                logger.warning("Fetching rule chapter %s failed: %s", chapter, exc)
        if points:
            content = _chapter_text(points)
        else:
            chapter = None
            try:
                content = anchor_section if target is anchor else _rule_section(target)
            except Exception as exc:
                logger.warning("Fetching rule section %s failed: %s", target["post_id"], exc)
                content = ""
        if content:
            evidence[year] = (slot, target, content, chapter, points)

    moved: list[dict] = []
    for year, (_slot, _target, _content, chapter, points) in evidence.items():
        if not points:
            continue
        for other, (_s, other_target, _c, other_chapter, other_points) in evidence.items():
            if other == year or not other_chapter or not other_points:
                continue
            try:
                moved.extend(_moved_rule_chunks(points, other_chapter, year_collections[other]))
            except Exception as exc:
                logger.warning("Searching %s for clauses moved out of %s failed: %s", other, chapter, exc)

    replace = {
        id(slot): {**target, "content": content, "section_expanded": True, "chapter_expanded": bool(chapter)}
        for slot, target, content, chapter, _points in evidence.values()
    }
    chapters = {(target.get("collection"), chapter) for _s, target, _c, chapter, _p in evidence.values() if chapter}
    sections = {(target.get("collection"), target.get("post_id")) for _s, target, _c, chapter, _p in evidence.values()}

    def covered(source: dict) -> bool:
        return (source.get("collection"), source.get("chapter")) in chapters or (
            source.get("collection"),
            source.get("post_id"),
        ) in sections

    expanded: list[dict] = []
    for source in sources:
        if id(source) in replace:
            expanded.append(replace[id(source)])
        elif not covered(source):
            expanded.append(source)
    seen = {(source.get("collection"), source.get("post_id"), source.get("content")) for source in expanded}
    for hit in moved:
        key = (hit.get("collection"), hit.get("post_id"), hit.get("content"))
        if key not in seen and not covered(hit):
            expanded.append(hit)
            seen.add(key)
    return expanded


async def _rerank_results(
    query: str,
    sources: list[dict],
    limit: int = 7,
    search_query: str | None = None,
    compare_rule_years: bool = False,
) -> list[dict]:
    """Re-rank search results using LLM-based relevance scoring.

    ``search_query`` is the standalone rewrite of a follow-up question.  The
    reranker sees it next to the user's words, because "바하는?" alone does
    not say what is being asked about.

    For an ordinary question the vector order's top RERANK_VECTOR_KEEP stay
    whatever their score, and the reranker fills the rest
    (``_vector_then_rerank``).

    On any failure the vector order is kept.  A successful rerank marks every
    returned item with ``rerank_score``.  For a question about changes
    between years the reranker is told that the other year's clauses are
    evidence too, and each year keeps its best hit.  The caller decides that
    (``compare_rule_years``) with ``_judge_rule_change``.
    """
    if not sources or len(sources) <= 1:
        return sources[:limit]

    docs = []
    for i, s in enumerate(sources):
        docs.append(f"[{i}] {s['source']}\n{_rerank_excerpt(s)}")
    docs_text = "\n\n".join(docs)

    question = f"질문: {query}"
    if search_query and search_query != query:
        question += f"\n(대화 맥락을 반영한 검색어: {search_query})"

    year_rule = (
        "이 질문은 규정이 연도에 따라 어떻게 달라졌는지 묻습니다. 같은 사항을 다루는 다른 연도의 규정 조항도 "
        "비교에 꼭 필요하므로, 질문에 적힌 연도의 문서가 아니어도 같은 사항이면 높게 평가하세요.\n"
        if compare_rule_years
        else ""
    )
    prompt = f"""다음 검색 결과가 사용자의 질문에 직접 답하는 정도를 0-10점으로 평가하세요.
문서 종류나 명목상 권위는 점수에 반영하지 마세요. 단어만 겹치고 종목·부품·조건이 다르면 낮게 평가하세요.
AARK의 `미해결` 또는 `답변 없음` 자료가 질문을 반복할 뿐 직접 답하지 않으면 낮게 평가하세요.
{year_rule}JSON 배열로만 응답하세요: [{{"index": 0, "score": 8}}, ...]

{question}

검색 결과:
{docs_text}"""

    text = await _generate_utility(
        "Re-ranking",
        prompt,
        max_output_tokens=RERANK_MAX_OUTPUT_TOKENS,
        thinking_level=RERANK_THINKING_LEVEL,
        timeout_s=RERANK_TIMEOUT_S,
        response_mime_type="application/json",
    )
    if text is None:
        return sources[:limit]
    try:
        match = re.search(r"\[.*\]", text, re.DOTALL)
        scores = json.loads(match.group()) if match else []
    except (json.JSONDecodeError, TypeError) as exc:
        logger.warning("Re-ranking returned unparsable JSON, using original results: %s", exc)
        return sources[:limit]
    score_map = {
        int(item["index"]): float(item["score"])
        for item in scores
        if isinstance(item, dict)
        and isinstance(item.get("index"), int)
        and 0 <= item["index"] < len(sources)
        and isinstance(item.get("score"), (int, float))
    }
    if not score_map:
        logger.warning("Re-ranking returned no usable scores, using original results")
        return sources[:limit]

    scored = []
    for i, s in enumerate(sources):
        item = dict(s)
        item["rerank_score"] = max(0.0, score_map.get(i, 0) - _aark_evidence_penalty(s))
        scored.append(item)
    if not compare_rule_years:
        return _vector_then_rerank(scored, limit)
    scored.sort(key=lambda x: (x["rerank_score"], x.get("score", 0)), reverse=True)
    kept = [item for item in scored if item["rerank_score"] >= RERANK_MIN_SCORE]
    if len(kept) < RERANK_MIN_KEEP:
        # 재순위 모델이 전부를 낮게 매기면 근거가 0개가 된다.  관련 없는 문서는 인용하지
        # 말라는 규칙이 프롬프트에 있으므로, 비워 두는 것보다 상위 몇 개를 남기는 편이 안전하다.
        kept = scored[: min(RERANK_MIN_KEEP, len(scored))]
    kept = kept[:limit]
    if compare_rule_years:
        kept = _with_each_rule_year(scored, kept, limit)
    return kept


async def search_and_stream(
    query: str,
    limit: int = 7,
    min_score: float = 0.0,
    history: list[dict] | None = None,
    collections: list[str] | None = None,
    category: str | None = None,
    competition: str | None = None,
    confidence: list[str] | None = None,
    exclude_qna_post_ids: set | None = None,
) -> AsyncIterator[str]:
    """
    Async generator that yields SSE-formatted events:
      - event: rewrite  (rewritten search query, if applicable)
      - event: sources  (JSON array of search results)
      - event: token    (single text token from LLM)
      - event: usage    (token usage metadata)
      - event: done     (stream finished)

    history: list of {"role": "user"|"assistant", "content": str} for multi-turn context.
    collections: list of collection keys ("qna", "rules") to search.
    exclude_qna_post_ids: Q&A posts to drop from the candidates.  Only the
        answer evaluation uses it, so that a question cannot be answered by
        retrieving its own official answer.
    Model routing is fixed: MODEL_CHAIN in order (Gemini Flash, then the
    previous Flash, then Flash-Lite), moving on only before the first token.
    """
    # Legacy callers may still pass ``confidence``; it is intentionally
    # ignored so AARK retrieval always covers the complete collection.
    del confidence
    available_chain = [key for key in MODEL_CHAIN if is_model_available(key)]
    if not available_chain:
        error = {
            "provider": "gemini",
            "code": "model_unavailable",
            "message": "no model in the fallback chain is available",
            "user_message": "답변 모델을 현재 사용할 수 없습니다. 잠시 후 다시 시도해주세요.",
            "retryable": True,
        }
        yield f"event: error\ndata: {json.dumps(error, ensure_ascii=False)}\n\n"
        yield "event: done\ndata: {}\n\n"
        return

    model = available_chain[0]
    model_config = MODEL_CONFIG[model]

    if model != PRIMARY_MODEL_KEY:
        reason = {
            "provider": "gemini",
            "code": "primary_unavailable",
            "message": "primary model is disabled or its provider is unavailable",
        }
        fallback_event = {
            "from": PRIMARY_MODEL_KEY,
            "to": model,
            "reason": reason,
        }
        yield f"event: fallback\ndata: {json.dumps(fallback_event, ensure_ascii=False)}\n\n"

    # Step 1: Rewrite query for better search if we have conversation history
    search_query = query
    rewritten = await _rewrite_query(query, history)
    if rewritten:
        search_query = rewritten
        yield f"event: rewrite\ndata: {json.dumps(rewritten, ensure_ascii=False)}\n\n"

    # Auto-detect the exact competition first; generic "전기" no longer
    # routes unrelated electrical questions into EV.
    normalized_search_query = _normalize_rule_query(search_query)
    original_normalized_query = _normalize_rule_query(query)
    competition = competition or _detect_competition(normalized_search_query) or _detect_competition(original_normalized_query)
    if not category:
        category = _COMPETITION_CATEGORY.get(competition)

    # Step 2: Search with (possibly rewritten) query without blocking the event loop.
    retrieval_started = time.monotonic()
    loop = asyncio.get_running_loop()
    sources, retrieval_meta = await loop.run_in_executor(
        None,
        lambda: search_with_metadata(
            normalized_search_query, limit, min_score, collections, category
        ),
    )

    # A rewrite can overfit a previous bad answer.  Preserve candidates found
    # directly from the user's correction as a second retrieval path.
    if rewritten:
        original_sources, original_meta = await loop.run_in_executor(
            None,
            lambda: search_with_metadata(
                original_normalized_query, limit, min_score, collections, category
            ),
        )
        merged: dict[tuple[str, str], dict] = {}
        for source in sources + original_sources:
            key = (source.get("source_key", ""), source.get("content", ""))
            previous = merged.get(key)
            if previous is None or source.get("score", 0) > previous.get("score", 0):
                merged[key] = source
        sources = sorted(merged.values(), key=lambda item: item.get("score", 0), reverse=True)
        sources = _balance_candidate_pool(sources, max(limit * 4, 24))
        retrieval_meta["candidate_count"] = len(sources)
        retrieval_meta["candidate_counts"] = _candidate_counts(sources)
        combined_failures = {
            **retrieval_meta.get("failed_collections", {}),
            **{f"original:{key}": value for key, value in original_meta.get("failed_collections", {}).items()},
        }
        retrieval_meta["failed_collections"] = combined_failures
        statuses = {retrieval_meta.get("status"), original_meta.get("status")}
        if "ok" in statuses and len(statuses) > 1:
            retrieval_meta["status"] = "partial"
        elif statuses == {"failed"}:
            retrieval_meta["status"] = "failed"

    if competition:
        effective_competition = retrieval_meta.get("query_hints", {}).get("competition_filter")
        alternatives = {effective_competition} if effective_competition else set()
        sources = [
            source
            for source in sources
            if _source_matches_competition(source, competition, alternatives)
        ]

    if exclude_qna_post_ids:
        sources = [
            source
            for source in sources
            if not (source.get("collection") == "qna" and source.get("post_id") in exclude_qna_post_ids)
        ]

    # Re-rank results for relevance
    retrieval_ms = round((time.monotonic() - retrieval_started) * 1000)
    rerank_started = time.monotonic()
    candidate_count = len(sources)
    # 연도 비교인지는 Flash-Lite 가 질문을 읽고 정한다.  후보에 두 해 이상의 규정이 없으면
    # 비교할 게 없으므로 묻지 않는다.
    compare_rule_years = len(_rule_years(sources)) >= 2 and await _judge_rule_change(
        query, search_query if rewritten else None
    )
    sources = await _rerank_results(
        query, sources, limit, search_query if rewritten else None, compare_rule_years=compare_rule_years
    )
    if compare_rule_years:
        sources = await loop.run_in_executor(None, _expand_rule_chapters, sources)
    rerank_ms = round((time.monotonic() - rerank_started) * 1000)
    # 후보가 0~1개면 재순위를 부르지 않는다.  실패(false)와 구분해 null 로 둔다.
    reranked = any("rerank_score" in source for source in sources) if candidate_count > 1 else None

    retrieval_event = {
        **retrieval_meta,
        "competition": competition,
        "category": category,
        "retrieval_ms": retrieval_ms,
        "rerank_ms": rerank_ms,
        "reranked": reranked,
        "compare_rule_years": compare_rule_years,
        "result_count": len(sources),
    }
    yield f"event: retrieval\ndata: {json.dumps(retrieval_event, ensure_ascii=False)}\n\n"

    # Yield sources event
    yield f"event: sources\ndata: {json.dumps(sources, ensure_ascii=False)}\n\n"

    if retrieval_meta.get("status") == "failed":
        error = {
            "provider": "retrieval",
            "code": "retrieval_failed",
            "message": json.dumps(retrieval_meta.get("failed_collections", {}), ensure_ascii=False)[:1000],
            "user_message": "참고 문서 검색에 실패해 근거 있는 답변을 생성하지 못했습니다. 잠시 후 다시 시도해주세요.",
            "retryable": True,
        }
        yield f"event: error\ndata: {json.dumps(error, ensure_ascii=False)}\n\n"
        yield "event: done\ndata: {}\n\n"
        return

    # Compress history for LLM context
    compressed = _compress_history(history) if history else history

    # Step 3: Stream from the selected provider
    if model_config["provider"] == "gemini":
        # Build Gemini contents
        user_prompt = _build_prompt(
            query,
            sources,
            search_query if rewritten else None,
            retrieval_meta.get("status", "ok"),
            compare_rule_years=compare_rule_years,
        )
        contents = []
        for msg in compressed or []:
            role = "model" if msg["role"] == "assistant" else "user"
            contents.append(types.Content(role=role, parts=[types.Part(text=msg["content"])]))
        contents.append(types.Content(role="user", parts=[types.Part(text=user_prompt)]))

        # 후보를 순서대로 시도한다.  토큰이 한 번이라도 나간 뒤의 실패는 되돌릴 수
        # 없으니 그때는 내려가지 않고 오류를 그대로 흘린다.  마지막 후보의 오류도
        # 그대로 나가서 사용자에게 전달되고 이용권이 환불된다.
        for index, attempt in enumerate(available_chain):
            has_next = index + 1 < len(available_chain)
            emitted_text = False
            failure: str | None = None

            async for event in _stream_gemini(
                contents,
                attempt,
                fallback_from=available_chain[0] if index else None,
                first_text_timeout_s=None if has_next else LAST_MODEL_FIRST_TOKEN_TIMEOUT_S,
            ):
                if event.startswith("event: token"):
                    emitted_text = True
                if event.startswith("event: error") and not emitted_text and has_next:
                    failure = event
                    break
                yield event

            if failure is None:
                break

            try:
                reason = json.loads(failure.split("data: ", 1)[1])
            except Exception:
                reason = {"provider": "gemini", "code": "provider_error"}
            # 여기서 버려지는 오류가 원인 그 자체다.  남기지 않으면 왜 내려갔는지
            # 알 수 없다 — 예전에는 이 오류가 사라져서 마지막 후보의 오류만 기록됐다.
            logger.warning(
                "Falling back from %s to %s: %s %s",
                attempt,
                available_chain[index + 1],
                reason.get("code"),
                str(reason.get("message"))[:200],
            )
            fallback_event = {
                "from": attempt,
                "to": available_chain[index + 1],
                "reason": reason,
            }
            yield f"event: fallback\ndata: {json.dumps(fallback_event, ensure_ascii=False)}\n\n"

    elif model_config["provider"] == "anthropic":
        if _anthropic is None:
            error_data = {
                "provider": "anthropic",
                "code": "authentication",
                "message": "Anthropic client unavailable",
                "user_message": "Claude 모델을 사용할 수 없습니다. 관리자에게 문의해주세요.",
                "retryable": False,
            }
            yield f"event: error\ndata: {json.dumps(error_data, ensure_ascii=False)}\n\n"
        else:
            emitted_text = False
            should_fallback = False
            async for event in _stream_anthropic(
                model, model_config, query, sources, compressed, search_query if rewritten else None,
                compare_rule_years=compare_rule_years,
            ):
                if event.startswith("event: token"):
                    emitted_text = True
                if event.startswith("event: error") and not emitted_text and is_model_available(FALLBACK_MODEL_KEY):
                    should_fallback = True
                    try:
                        reason = json.loads(event.split("data: ", 1)[1])
                    except Exception:
                        reason = {"provider": "anthropic", "code": "provider_error"}
                    fallback_event = {"from": model, "to": FALLBACK_MODEL_KEY, "reason": reason}
                    yield f"event: fallback\ndata: {json.dumps(fallback_event, ensure_ascii=False)}\n\n"
                    break
                yield event

            if should_fallback:
                user_prompt = _build_prompt(
                    query,
                    sources,
                    search_query if rewritten else None,
                    retrieval_meta.get("status", "ok"),
                    compare_rule_years=compare_rule_years,
                )
                contents = []
                for msg in compressed or []:
                    role = "model" if msg["role"] == "assistant" else "user"
                    contents.append(types.Content(role=role, parts=[types.Part(text=msg["content"])]))
                contents.append(types.Content(role="user", parts=[types.Part(text=user_prompt)]))
                async for event in _stream_gemini(contents, FALLBACK_MODEL_KEY, fallback_from=model):
                    yield event

    yield "event: done\ndata: {}\n\n"
