"""Answer-quality evaluation against the Q&A board's official answers.

Each sampled Q&A post supplies a question (the text before ``[답변]``) and a
gold answer (the official reply).  The question goes through the real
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


def sample_posts(n: int, seed: int, since: str, until: str) -> list[dict]:
    """Single-chunk answered posts, so question and gold answer are complete."""
    collection = chat.COLLECTIONS["qna"]
    chunks: dict[object, list[dict]] = {}
    offset = None
    while True:
        points, offset = chat._qdrant.scroll(
            collection_name=collection,
            limit=1024,
            offset=offset,
            with_payload=["id", "date", "title", "category", "content", "chunk_index"],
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
                "question": split[0],
                "gold": split[1],
            }
        )
    posts.sort(key=lambda post: str(post["post_id"]))
    random.Random(seed).shuffle(posts)
    return posts[:n]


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
        "reranked": sum(1 for row in rows if row.get("reranked")),
        "fallbacks": sum(row["fallbacks"] for row in rows),
        "first_token_p50_s": round(statistics.median(first_tokens), 1) if first_tokens else None,
        "leaked_source_post": sum(1 for row in rows if row["leaked_source_post"]),
    }


async def run(args: argparse.Namespace) -> None:
    posts = sample_posts(args.n, args.seed, args.since, args.until)
    print(f"sampled {len(posts)} posts ({args.since} .. {args.until}, seed {args.seed})", flush=True)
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
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    chat.init_resources()
    logging.getLogger(chat.__name__).addHandler(PIPELINE_LOG)
    logging.getLogger(chat.__name__).propagate = False
    if args.no_rerank:
        async def keep_vector_order(_query, sources, limit=7, _search_query=None):
            return sources[:limit]

        chat._rerank_results = keep_vector_order
    if args.rerank_min_score is not None:
        chat.RERANK_MIN_SCORE = args.rerank_min_score
    if args.rerank_min_keep is not None:
        chat.RERANK_MIN_KEEP = args.rerank_min_keep
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
