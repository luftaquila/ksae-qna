# 검색 성능 비교

`src/sparse_migrate.py`로 만든 `*-v2`(dense + BGE-M3 sparse) 컬렉션과
운영 중인 v1(dense + `MatchText` 하이브리드)을 비교한다.
두 쪽의 dense 벡터는 비트 단위로 동일하므로 차이는 두 번째 검색 arm뿐이다.

```sh
echo "<qdrant-api-key>" > /tmp/qk.txt      # 세 스크립트 공통
python bench/retrieval_bench.py            # v1 vs v2, 어휘·의미 과제 (정답 있음)
python bench/fusion_bench.py               # dense / sparse / RRF / DBSF 비교
python bench/realquery_bench.py            # 실사용 질의 40개, 결과 차이·지연
```

`realquery_bench.py`는 운영 DB에서 뽑은 질의를 `/tmp/realq.json`에서 읽는다.

규정 임베딩(2026) A/B 비교는 아래 스크립트를 사용합니다.

```sh
QDRANT_API_KEY=... \
python bench/rules_reembed_bench.py \
  --baseline-collection ksae-formula-rules \
  --candidate-collection ksae-formula-rules-reembed \
  --chunks data/processed/rules_chunks.json \
  --samples-per-task 60 \
  --limit 10 \
  --output bench/output/rules-reembed-bench.json
```

2026년 전체 규정 문서(차량기술규정 외 경기진행/심사/안전규정 포함)로 이동한 `rules-2026` 파이프라인은
`data/processed/rules-2026/rules-2026-all-chunks.json` 기준으로 비교할 때도 동일 스크립트를 사용합니다.

```sh
python bench/rules_reembed_bench.py \
  --chunks data/processed/rules-2026/rules-2026-all-chunks.json \
  --baseline-collection ksae-formula-rules \
  --candidate-collection <new-rule-collection> \
  --qdrant-url https://vectordb.luftaquila.io:443 \
  --api-key "$QDRANT_API_KEY" \
  --samples-per-task 60 \
  --limit 10 \
  --output bench/output/rules-2026-reembed-bench.json
```

## 측정 결과 요약 (2026-08-07, ksae-aark-kb 4,153점)

정답이 있는 합성 과제에서는 sparse가 어휘 검색에 강했지만,
**실사용 질의에서는 sparse-only가 어휘 우연 일치로 엉뚱한 결과를 냈다.**
결론은 `CLAUDE.md`의 Vector Search 절 참조.

## 부품 번호 전문 검색 arm (2026-12)

```sh
QDRANT_API_KEY=... python bench/lexical_arm_bench.py --per-collection 80
```

부품 번호(UL94, V-0, M8 …)를 문장으로 묻는 질문("UL94 V-0 써도 되나요?")으로
`search_with_metadata`의 세 가지 변형을 비교한다. 정답은 그 토큰이 든 문서다.

| 컬렉션 | 변형 | 후보 풀 recall | hit@7 | MRR |
|---|---|---|---|---|
| Q&A | dense | 0.463 | 0.362 | 0.230 |
| Q&A | 질문 전체 arm (이전) | 0.463 | 0.362 | 0.230 |
| Q&A | + 부품 번호 arm, 하한 예외 | **0.762** | **0.438** | **0.298** |
| AARK | dense | 0.300 | 0.237 | 0.163 |
| AARK | 질문 전체 arm (이전) | 0.300 | 0.237 | 0.163 |
| AARK | + 부품 번호 arm, 하한 예외 | **0.800** | **0.425** | **0.311** |

질문 전체 arm 은 문장 질문에서 결과가 없어 dense 와 같다. 실사용 질문 333개 중
질문 전체 arm 이 무엇이든 찾은 경우는 23개(6.9%)였고 그중 22개는 부품 번호가 없는 짧은 키워드
질문이었다. 부품 번호 arm 만 붙이고 코사인 하한(0.5)을 그대로 두면 후보 풀 recall 은
0.500 / 0.325 에 그친다 — 하한이 찾은 문서를 지운다.

## 예전 규정 컬렉션 대체 확인

```sh
QDRANT_API_KEY=... python bench/legacy_rules_coverage.py
```

`ksae-formula-rules`(161점)의 각 청크와 가장 가까운 `ksae-rules-formula-vehicle-technical-2026-v2`
청크의 코사인: p10 0.856, p50 0.941. 0.8 이상 98.8%, 0.7 이상 100%.

## 답변 품질 평가

```sh
QDRANT_API_KEY=... GOOGLE_API_KEY=... \
python bench/answer_eval.py --n 20 --since 2022-01-01 --delay 5 --out bench/output/eval.jsonl
```

Q&A 게시판에서 한 청크로 된 답변 글을 뽑아 `[답변]` 앞을 질문, 뒤를 정답으로 쓴다. 질문을 실제
파이프라인(재작성·검색·재순위·생성)에 넣되 원본 글은 후보에서 뺀다(`exclude_qna_post_ids`).
채점 모델이 0(틀림)·1(부분)·2(일치)로 매긴다. 공식 답변은 작성일 당시 규정 기준이라, 2026 규정을
근거로 차이를 짚은 답은 1 이상으로 매기게 했다.

- 문항마다 Gemini 를 세 번 부른다. 운영 키가 무료 티어면 하루 한도를 운영과 나눠 쓴다
- 같은 `--seed`로 `--no-rerank`, `--rerank-min-score 5` 등을 바꿔 돌려 비교한다
- 결과는 JSONL 한 줄에 한 문항, 요약은 `*.summary.json`. 문항별 `pipeline_warnings`에 폴백·재순위
  실패 로그가 남는다
