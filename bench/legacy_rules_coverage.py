"""Does the 2026 Formula 차량기술규정 collection cover the legacy rules collection?

``ksae-formula-rules`` is an older, undated chunking of the Formula 차량기술규정.
Search leaves it out once the 2026 v2 collection exists (see
``_legacy_rules_superseded`` in src/chat.py).  This script checks that nothing
is lost: for every legacy chunk it finds the most similar 2026 chunk by dense
cosine and reports how many legacy chunks have a close counterpart.  The
legacy chunks with the weakest match are printed for reading by hand.

    QDRANT_API_KEY=... python bench/legacy_rules_coverage.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np
from qdrant_client import QdrantClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

LEGACY = "ksae-formula-rules"
SUCCESSOR = "ksae-rules-formula-vehicle-technical-2026-v2"


def load(client: QdrantClient, collection: str) -> tuple[np.ndarray, list[str]]:
    vectors: list[list[float]] = []
    texts: list[str] = []
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=collection,
            limit=256,
            offset=offset,
            with_payload=["content", "chunk_text"],
            with_vectors=True,
        )
        for point in points:
            vector = point.vector
            if isinstance(vector, dict):
                vector = vector.get("dense")
            if vector is None:
                continue
            payload = point.payload or {}
            vectors.append(vector)
            texts.append(payload.get("content") or payload.get("chunk_text") or "")
        if offset is None:
            break
    matrix = np.asarray(vectors, dtype=np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix, texts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--qdrant-url", default=os.environ.get("QDRANT_URL", "https://vectordb.luftaquila.io:443"))
    parser.add_argument("--legacy", default=LEGACY)
    parser.add_argument("--successor", default=SUCCESSOR)
    parser.add_argument("--show", type=int, default=10, help="weakest legacy chunks to print")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    client = QdrantClient(url=args.qdrant_url, api_key=os.environ.get("QDRANT_API_KEY"), timeout=30)
    legacy_vectors, legacy_texts = load(client, args.legacy)
    successor_vectors, successor_texts = load(client, args.successor)

    similarity = legacy_vectors @ successor_vectors.T
    best = similarity.max(axis=1)
    best_index = similarity.argmax(axis=1)

    summary = {
        "legacy_points": len(legacy_texts),
        "successor_points": len(successor_texts),
        "best_cosine_p10": round(float(np.percentile(best, 10)), 3),
        "best_cosine_p50": round(float(np.percentile(best, 50)), 3),
        **{
            f"share_at_least_{threshold}": round(float((best >= threshold).mean()), 3)
            for threshold in (0.9, 0.85, 0.8, 0.7)
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    print(f"\nweakest {args.show} legacy chunks:")
    weakest = []
    for i in np.argsort(best)[: args.show]:
        item = {
            "cosine": round(float(best[i]), 3),
            "legacy": " ".join(legacy_texts[i].split())[:160],
            "closest_2026": " ".join(successor_texts[best_index[i]].split())[:160],
        }
        weakest.append(item)
        print(json.dumps(item, ensure_ascii=False))

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            json.dumps({"summary": summary, "weakest": weakest}, ensure_ascii=False, indent=2) + "\n"
        )


if __name__ == "__main__":
    main()
