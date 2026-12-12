"""Answer-quality evaluation against the Q&A board's official answers.

Each sampled Q&A post supplies a question and a gold answer (the official
reply).  The question stored in the collection is cut at 100 tokens, so the
full question is fetched from the board's reply page, which repeats the
original post (``--offline`` uses only posts whose question was not cut).  The question goes through the real
pipeline — rewrite, search, rerank, generation — with the post itself removed
from the candidates, so the bot cannot simply quote its own gold answer.  A
judge model then compares the bot's answer with the official one:

  2  same conclusion, key conditions present
  1  partly right: hedged, a key condition missing, or a different but
     defensible reading
  0  wrong, contradicts the official answer, or does not answer

The official answer reflects the rules of its date.  The judge is told that a
bot answer which follows the 2026 rules and names the difference is not wrong.

Every question costs one answer call, one rerank call, and one judge call on
the configured Gemini key.  On a free-tier key, keep ``--n`` small or spread
runs over days; ``--delay`` spaces the questions out.

    QDRANT_API_KEY=... GOOGLE_API_KEY=... \\
    python bench/answer_eval.py --n 30 --since 2022-01-01 --out bench/output/eval.jsonl

Compare settings by running twice with the same ``--seed``, for example with
``--no-rerank`` or ``--rerank-min-score 5``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
import re
import statistics
import sys
import time
import warnings
from pathlib import Path
from urllib.parse import parse_qs, urlparse

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from google.genai import types  # noqa: E402

import src.chat as chat  # noqa: E402

class _Collect(logging.Handler):
    """Keeps the pipeline's warnings for the current question."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage().splitlines()[0][:300])


PIPELINE_LOG = _Collect()

JUDGE_PROMPT = """자작자동차 대회 Q&A 게시판의 질문, 대회 측 공식 답변, 챗봇 답변이 있습니다.
챗봇 답변이 공식 답변과 같은 결론인지 평가하세요.

- 2: 결론(허용/불가/조건)이 같고 핵심 조건이 빠지지 않았다.
- 1: 일부만 맞다. 결론을 유보했거나, 핵심 조건이 빠졌거나, 다르지만 근거가 있는 해석이다.
- 0: 결론이 반대이거나 틀렸거나 질문에 답하지 않았다.

공식 답변은 작성일({date}) 당시 규정 기준입니다. 챗봇이 2026 규정을 근거로 공식 답변과
다른 결론을 내면서 그 차이를 짚었다면 1 이상으로 평가하세요.
JSON 객체 하나로만 답하세요: {{"score": 0, "reason": "한 문장"}}

[질문]
{question}

[공식 답변]
{gold}

[챗봇 답변]
{answer}"""


def split_post(content: str) -> tuple[str, str] | None:
    if "[답변]" not in content:
        return None
    question, gold = content.split("[답변]", 1)
    question = re.sub(r"^\s*\[질문\]\s*", "", question).strip()
    gold = gold.strip()
    if len(question) < 10 or len(gold) < 10:
        return None
    return question, gold


def candidate_posts(seed: int, since: str, until: str) -> list[dict]:
    """Single-chunk answered posts in a seeded order.

    Single-chunk keeps the gold answer complete.  The question stored in the
    chunk is not: the chunker cuts it at 100 tokens and appends " ...", which
    for 2022-2024 posts is usually the board's form instructions and nothing
    of the actual question.  ``resolve_question`` gets the full one.
    """
    collection = chat.COLLECTIONS["qna"]
    chunks: dict[object, list[dict]] = {}
    offset = None
    while True:
        points, offset = chat._qdrant.scroll(
            collection_name=collection,
            limit=1024,
            offset=offset,
            with_payload=["id", "date", "title", "category", "content", "chunk_index", "url"],
            with_vectors=False,
        )
        for point in points:
            payload = point.payload or {}
            chunks.setdefault(payload.get("id"), []).append(payload)
        if offset is None:
            break

    posts = []
    for post_id, parts in chunks.items():
        if post_id is None or len(parts) != 1:
            continue
        payload = parts[0]
        date = str(payload.get("date") or "")
        if not (since <= date <= until):
            continue
        split = split_post(payload.get("content") or "")
        if not split:
            continue
        posts.append(
            {
                "post_id": post_id,
                "date": date,
                "category": payload.get("category") or "",
                "title": payload.get("title") or "",
                "url": payload.get("url") or "",
                "stored_question": split[0],
                "gold": split[1],
            }
        )
    posts.sort(key=lambda post: str(post["post_id"]))
    random.Random(seed).shuffle(posts)
    return posts


_ORIGINAL_SEPARATOR = re.compile(r"={10,}\s*원\s*글\s*={10,}")
# 2022 년부터 게시판 글쓰기 양식에 들어 있는 안내문.  작성자가 지우지 않고 올린 글이 많다.
_FORM_GUIDE = re.compile(r"질문 글 작성 시 아래 내용 참고.*?본 안내 글은 삭제 후 아래 항목만 작성\s*바랍니다\.?", re.S)
_SCHOOL_FIELD = re.compile(r"학교명\s*\(팀명\)\s*:.*?(?=\s\d+\s*\.\s|$)")


def clean_question(title: str, body: str) -> str:
    body = body.replace("\ufeff", "")
    body = _FORM_GUIDE.sub(" ", body)
    body = " ".join(body.split())
    body = _SCHOOL_FIELD.sub("", body)
    body = re.sub(r"^\s*1\s*\.\s*(?=\d+\s*\.)", "", body).strip()
    return f"{title}\n{body}" if title else body


def resolve_question(post: dict, offline: bool, cache: dict) -> str | None:
    """The full question of a post, or None when it cannot be had.

    The chunk's ``url`` is the board's reply page, which repeats the
    original post after a "=== 원 글 ===" separator.  Offline, only posts
    whose stored question was not cut are usable.
    """
    key = str(post["post_id"])
    if key in cache:
        return cache[key]
    stored = post["stored_question"]
    if offline:
        if stored.rstrip().endswith("..."):
            return None
        title, _, body = stored.partition("\n")
        return clean_question(title.strip(), body)

    from src import crawler  # network only when needed

    query = parse_qs(urlparse(post["url"]).query)
    number = (query.get("number") or [""])[0]
    if not number.isdigit():
        return None
    try:
        detail = crawler.crawl_detail_page(int(number))
    except Exception as exc:  # noqa: BLE001 - one unreachable post must not stop the run
        print(f"  post {key}: fetch failed ({str(exc)[:80]})", flush=True)
        return None
    finally:
        time.sleep(crawler.DEFAULT_DELAY)
    parts = _ORIGINAL_SEPARATOR.split(detail.get("body") or "", maxsplit=1)
    if len(parts) != 2 or len(parts[1].strip()) < 10:
        return None
    question = clean_question(post["title"], parts[1])
    cache[key] = question
    return question


async def answer(post: dict) -> dict:
    PIPELINE_LOG.lines = []
    started = time.monotonic()
    first_token = None
    text = ""
    record: dict = {"sources": [], "errors": [], "fallbacks": 0}
    async for event in chat.search_and_stream(
        post["question"],
        limit=7,
        min_score=0.5,
        exclude_qna_post_ids={post["post_id"]},
    ):
        head, _, data = event.partition("\ndata: ")
        name = head.removeprefix("event: ").strip()
        try:
            payload = json.loads(data.strip()) if data.strip() else None
        except json.JSONDecodeError:
            payload = data.strip()
        if name == "token" and isinstance(payload, str):
            if first_token is None:
                first_token = time.monotonic() - started
            text += payload
        elif name == "sources" and isinstance(payload, list):
            record["sources"] = [
                {
                    "collection": source.get("collection"),
                    "post_id": source.get("post_id"),
                    "source": source.get("source"),
                    "rerank_score": source.get("rerank_score"),
                }
                for source in payload
            ]
        elif name == "retrieval" and isinstance(payload, dict):
            record["reranked"] = payload.get("reranked")
            record["retrieval_ms"] = payload.get("retrieval_ms")
            record["rerank_ms"] = payload.get("rerank_ms")
        elif name == "usage" and isinstance(payload, dict):
            record["model"] = payload.get("resolved_model_id")
            record["finish_reason"] = payload.get("finish_reason")
            record["thinking_tokens"] = payload.get("thinking_tokens")
        elif name == "fallback":
            record["fallbacks"] += 1
        elif name == "error" and isinstance(payload, dict):
            record["errors"].append(payload.get("code"))
    record["answer"] = text
    record["pipeline_warnings"] = PIPELINE_LOG.lines
    record["first_token_s"] = round(first_token, 1) if first_token is not None else None
    record["total_s"] = round(time.monotonic() - started, 1)
    record["leaked_source_post"] = any(
        source["collection"] == "qna" and source["post_id"] == post["post_id"]
        for source in record["sources"]
    )
    return record


async def judge(post: dict, bot_answer: str, model: str) -> dict:
    prompt = JUDGE_PROMPT.format(
        date=post["date"], question=post["question"][:3000], gold=post["gold"][:3000], answer=bot_answer[:6000]
    )
    try:
        response = await asyncio.wait_for(
            chat._gemini.aio.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    max_output_tokens=4096,
                    response_mime_type="application/json",
                    thinking_config=types.ThinkingConfig(thinking_level="low"),
                    http_options=types.HttpOptions(timeout=60_000),
                ),
            ),
            60,
        )
        if chat._finish_reason_name(response) not in (None, "STOP"):
            return {"score": None, "reason": f"judge finish_reason={chat._finish_reason_name(response)}"}
        verdict = json.loads(chat._gemini_text(response))
        score = verdict.get("score")
        if score not in (0, 1, 2):
            return {"score": None, "reason": f"judge returned {verdict!r}"[:300]}
        return {"score": score, "reason": str(verdict.get("reason") or "")[:500]}
    except Exception as exc:  # noqa: BLE001 - a judge failure must not stop the run
        return {"score": None, "reason": f"judge failed: {str(exc)[:200]}"}


def summarize(rows: list[dict]) -> dict:
    scored = [row["judge"]["score"] for row in rows if row["judge"]["score"] is not None]
    first_tokens = [row["first_token_s"] for row in rows if row["first_token_s"] is not None]
    return {
        "questions": len(rows),
        "judged": len(scored),
        "mean_score": round(statistics.mean(scored), 3) if scored else None,
        "score_counts": {score: scored.count(score) for score in (0, 1, 2)},
        "answer_errors": sum(1 for row in rows if row["errors"] and not row["answer"]),
        "truncated": sum(1 for row in rows if row.get("finish_reason") not in (None, "STOP")),
        "reranked": sum(1 for row in rows if row.get("reranked") is True),
        "rerank_failed": sum(1 for row in rows if row.get("reranked") is False),
        "rerank_skipped": sum(1 for row in rows if row.get("reranked") is None),
        "fallbacks": sum(row["fallbacks"] for row in rows),
        "first_token_p50_s": round(statistics.median(first_tokens), 1) if first_tokens else None,
        "leaked_source_post": sum(1 for row in rows if row["leaked_source_post"]),
    }


def pick_posts(args: argparse.Namespace) -> list[dict]:
    cache_path = Path(args.question_cache) if args.question_cache else None
    cache = json.loads(cache_path.read_text()) if cache_path and cache_path.exists() else {}
    posts, skipped = [], 0
    for post in candidate_posts(args.seed, args.since, args.until):
        if len(posts) >= args.n:
            break
        question = resolve_question(post, args.offline, cache)
        if not question:
            skipped += 1
            continue
        posts.append({**post, "question": question})
    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n")
    print(
        f"sampled {len(posts)} posts ({args.since} .. {args.until}, seed {args.seed}), "
        f"skipped {skipped} without a full question",
        flush=True,
    )
    return posts


async def run(args: argparse.Namespace) -> None:
    posts = pick_posts(args)
    out = Path(args.out) if args.out else None
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("")
    rows = []
    for index, post in enumerate(posts, 1):
        if index > 1 and args.delay:
            await asyncio.sleep(args.delay)
        record = await answer(post)
        record["judge"] = await judge(post, record["answer"], args.judge_model) if record["answer"] else {
            "score": None,
            "reason": "no answer",
        }
        row = {**post, **record, "settings": vars(args)}
        rows.append(row)
        print(
            f"[{index}/{len(posts)}] post {post['post_id']} ({post['date']}) "
            f"score={record['judge']['score']} first_token={record['first_token_s']}s "
            f"reranked={record.get('reranked')} errors={record['errors']}",
            flush=True,
        )
        if out:
            with out.open("a") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    summary = summarize(rows)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if out:
        out.with_suffix(".summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--seed", type=int, default=20261211)
    parser.add_argument("--since", default="2022-01-01", help="earliest post date, YYYY-MM-DD")
    parser.add_argument("--until", default="9999-12-31", help="latest post date, YYYY-MM-DD")
    parser.add_argument("--delay", type=float, default=5.0, help="seconds between questions")
    parser.add_argument("--judge-model", default=chat.MODEL_CONFIG[chat.MODEL_CHAIN[1]]["model_id"])
    parser.add_argument("--no-rerank", action="store_true", help="keep the vector order")
    parser.add_argument("--rerank-min-score", type=float, default=None)
    parser.add_argument("--rerank-min-keep", type=int, default=None)
    parser.add_argument(
        "--offline",
        action="store_true",
        help="do not fetch questions from the board; use only posts whose stored question is complete",
    )
    parser.add_argument("--question-cache", default="", help="JSON file that keeps fetched questions between runs")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    chat.init_resources()
    logging.getLogger(chat.__name__).addHandler(PIPELINE_LOG)
    logging.getLogger(chat.__name__).propagate = False
    if args.no_rerank:
        async def keep_vector_order(_query, sources, limit=7, _search_query=None, **_kwargs):
            return sources[:limit]

        chat._rerank_results = keep_vector_order
    if args.rerank_min_score is not None:
        chat.RERANK_MIN_SCORE = args.rerank_min_score
    if args.rerank_min_keep is not None:
        chat.RERANK_MIN_KEEP = args.rerank_min_keep
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
