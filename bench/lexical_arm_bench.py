"""Full-text arm of the hybrid search: whole query vs. part-number tokens.

``MatchText`` matches only points that contain every word of its text.  With
the whole question as that text, a sentence such as "UL94 V-0 써도 되나요?"
matches nothing, so the lexical arm never fires for the part numbers that need
it most.  This bench asks part-number questions as sentences and compares
four variants of ``search_with_metadata``:

  dense        no full-text arm
  whole        full-text arm with the whole query (the behaviour before 2026-12)
  codes_floor  whole-query arm plus an arm with the part-number tokens only
  codes        as codes_floor, and hits containing every part number are kept
               below the cosine floor (the behaviour from 2026-12)

Gold: a candidate is relevant when its content contains the token as a whole
token.  Tokens are sampled from readable chunks only: base64 runs pasted into
a post look like part numbers but are filtered out of search.  Metrics
are recall in the candidate pool handed to the reranker, hit@7 in cosine
order (what is used when the reranker fails), and MRR over the pool.

    QDRANT_API_KEY=... python bench/lexical_arm_bench.py --per-collection 80
"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import time
import warnings
from collections import Counter
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qdrant_client import QdrantClient  # noqa: E402
from sentence_transformers import SentenceTransformer  # noqa: E402

import src.chat as chat  # noqa: E402

TEMPLATES = (
    "{t} 사용해도 되나요?",
    "{t} 규정상 문제 없나요",
    "{t} 써도 검차 통과 가능한가요?",
    "{t} 관련해서 알려주세요",
)


def scroll_contents(client: QdrantClient, collection: str) -> list[str]:
    contents: list[str] = []
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=collection,
            limit=512,
            offset=offset,
            with_payload=["content", "chunk_text"],
            with_vectors=False,
        )
        for point in points:
            payload = point.payload or {}
            contents.append(payload.get("content") or payload.get("chunk_text") or "")
        if offset is None:
            return contents


def sample_tokens(contents: list[str], n: int, rng: random.Random, max_df: int) -> list[str]:
    df: Counter[str] = Counter()
    for content in contents:
        if chat._looks_encoded(content):
            continue  # base64 runs look like part numbers but are never sources
        for token in set(ORIGINAL_CODE_TOKENS(content)):
            # part numbers only: measurements (355mm, 500cc) never lift the floor
            if len(token) >= 3 and not chat._MEASUREMENT_TOKEN_RE.fullmatch(token):
                df[token] += 1
    candidates = sorted(token for token, count in df.items() if count <= max_df)
    rng.shuffle(candidates)
    return candidates[:n]


def run_variant(name: str, queries: list[tuple[str, str]], collection_key: str, min_score: float) -> dict:
    # (full-text arms, part-number tokens, floor exemption check).  Without
    # tokens nothing is exempt from the cosine floor, which is how search
    # behaved before 2026-12.
    never = lambda _content, _token: False  # noqa: E731
    variants = {
        "dense": (lambda _query: [], lambda _query: [], never),
        "whole": (lambda query: [query] if query else [], lambda _query: [], never),
        "codes_floor": (ORIGINAL_MATCH_TEXTS, ORIGINAL_CODE_TOKENS, never),
        "codes": (ORIGINAL_MATCH_TEXTS, ORIGINAL_CODE_TOKENS, ORIGINAL_CONTAINS),
    }
    chat._lexical_match_texts, chat._lexical_code_tokens, chat._contains_code_token = variants[name]
    chat._search_cache.clear()
    in_pool = hit7 = 0
    rr: list[float] = []
    elapsed: list[float] = []
    for query, token in queries:
        started = time.monotonic()
        hits, _meta = chat.search_with_metadata(query, 7, min_score, [collection_key])
        elapsed.append(time.monotonic() - started)
        rank = next(
            (
                i + 1
                for i, hit in enumerate(hits)
                if ORIGINAL_CONTAINS(hit.get("content") or "", token)
            ),
            None,
        )
        if rank:
            in_pool += 1
            hit7 += rank <= 7
            rr.append(1.0 / rank)
        else:
            rr.append(0.0)
    n = len(queries)
    return {
        "variant": name,
        "collection": collection_key,
        "min_score": min_score,
        "queries": n,
        "pool_recall": round(in_pool / n, 3),
        "hit@7": round(hit7 / n, 3),
        "mrr": round(sum(rr) / n, 3),
        "p50_ms": round(statistics.median(elapsed) * 1000),
    }


ORIGINAL_MATCH_TEXTS = chat._lexical_match_texts
ORIGINAL_CODE_TOKENS = chat._lexical_code_tokens
ORIGINAL_CONTAINS = chat._contains_code_token


class _MemoEncoder:
    """Each query is embedded once and reused by every variant."""

    def __init__(self, model):
        self._model = model
        self._cache = {}

    def encode(self, text):
        if text not in self._cache:
            self._cache[text] = self._model.encode(text)
        return self._cache[text]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--qdrant-url", default=os.environ.get("QDRANT_URL", "https://vectordb.luftaquila.io:443"))
    parser.add_argument("--per-collection", type=int, default=80)
    parser.add_argument("--max-df", type=int, default=5, help="skip tokens found in more points than this")
    parser.add_argument("--seed", type=int, default=20261211)
    parser.add_argument("--collections", default="qna,kb")
    parser.add_argument("--min-score", type=float, default=0.5, help="the chat route passes 0.5")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    client = QdrantClient(url=args.qdrant_url, api_key=os.environ.get("QDRANT_API_KEY"), timeout=30)
    chat._qdrant = client
    chat._model = _MemoEncoder(SentenceTransformer(chat.EMBEDDING_MODEL))
    rng = random.Random(args.seed)

    results = []
    for key in args.collections.split(","):
        collection = chat.COLLECTIONS[key]
        contents = scroll_contents(client, collection)
        if key == "qna":
            contents = [c for c in contents if "[답변]" in c]
        tokens = sample_tokens(contents, args.per_collection, rng, args.max_df)
        queries = [(TEMPLATES[i % len(TEMPLATES)].format(t=token), token) for i, token in enumerate(tokens)]
        print(f"{key}: {len(contents)} points, {len(queries)} part-number queries", flush=True)
        for variant in ("dense", "whole", "codes_floor", "codes"):
            result = run_variant(variant, queries, key, args.min_score)
            results.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
    chat._lexical_match_texts = ORIGINAL_MATCH_TEXTS
    chat._lexical_code_tokens = ORIGINAL_CODE_TOKENS
    chat._contains_code_token = ORIGINAL_CONTAINS

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
