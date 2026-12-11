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
`search_with_metadata`의 네 가지 변형을 비교한다. 정답은 그 토큰이 토큰 단위로 든 문서다.
토큰은 읽을 수 있는 조각에서, 단위가 붙은 수치(355mm, 500cc)를 빼고 뽑는다 — base64
덩어리(7211번 글)는 부품 번호처럼 보이지만 검색에서 걸러지고, 수치는 하한 예외를 받지 않는다.
2026-12-11 측정, 하한 0.5:

| 컬렉션 | 변형 | 후보 풀 recall | hit@7 | MRR |
|---|---|---|---|---|
| Q&A | dense | 0.463 | 0.412 | 0.300 |
| Q&A | 질문 전체 arm (이전) | 0.463 | 0.412 | 0.300 |
| Q&A | + 부품 번호 arm | 0.588 | 0.463 | 0.326 |
| Q&A | + 부품 번호 arm, 하한 예외 (현재) | **0.787** | **0.525** | **0.375** |
| AARK | dense | 0.325 | 0.275 | 0.224 |
| AARK | 질문 전체 arm (이전) | 0.325 | 0.275 | 0.224 |
| AARK | + 부품 번호 arm | 0.362 | 0.287 | 0.238 |
| AARK | + 부품 번호 arm, 하한 예외 (현재) | **0.800** | **0.438** | **0.309** |

질문 전체 arm 은 문장 질문에서 결과가 없어 dense 와 같다. 실사용 질문 333개 중
질문 전체 arm 이 무엇이든 찾은 경우는 23개(6.9%)였고 그중 22개는 부품 번호가 없는 짧은 키워드
질문이었다. 부품 번호 arm 만 붙이면 개선이 작다 — 찾은 문서를 코사인 하한이 지운다.

공개 HTTPS 경유라 지연(`p50_ms`)은 참고만 한다. Q&A 는 뒷조각이 있으면 첫 조각을 한 번 더
조회하므로 왕복이 하나 늘어난다(클러스터 안에서는 수 ms).

## 예전 규정 컬렉션 대체 확인

```sh
QDRANT_API_KEY=... python bench/legacy_rules_coverage.py
```

`ksae-formula-rules`(161점)의 각 청크와 가장 가까운 `ksae-rules-formula-vehicle-technical-2026-v2`
청크의 코사인: p10 0.856, p50 0.941. 0.8 이상 98.8%, 0.7 이상 100%.

## 답변 품질 평가

```sh
QDRANT_API_KEY=... GOOGLE_API_KEY=... \
python bench/answer_eval.py --n 20 --since 2022-01-01 --delay 5 \
  --question-cache bench/output/questions.json --out bench/output/eval.jsonl
```

Q&A 게시판에서 한 청크로 된 답변 글을 뽑아 `[답변]` 뒤를 정답으로 쓴다. **질문은 컬렉션에
저장된 것을 쓰지 않는다** — 청커가 질문을 100토큰에서 자르고 " ..."를 붙여서, 2022~2024년 글의
84~94%는 게시판 양식 안내문만 남고 실제 질문이 없다(그대로 쓰면 챗봇이 무엇을 묻는지 되묻고
0점을 받는다). 그래서 청크의 `url`(답글 페이지)을 게시판에서 받아 "=== 원 글 ===" 뒤의 원글을
질문으로 쓴다. 양식 안내문과 학교명은 떼어 낸다. 원글을 못 얻은 글은 건너뛴다.
`--offline`은 게시판에 접속하지 않고 질문이 잘리지 않은 글만 쓴다(짧은 질문으로 치우친다).
`--question-cache`로 받은 질문을 파일에 남겨 같은 `--seed` 재실행 때 다시 받지 않는다.
질문을 실제 파이프라인(재작성·검색·재순위·생성)에 넣되 원본 글은 후보에서 뺀다(`exclude_qna_post_ids`).
채점 모델이 0(틀림)·1(부분)·2(일치)로 매긴다. 공식 답변은 작성일 당시 규정 기준이라, 2026 규정을
근거로 차이를 짚은 답은 1 이상으로 매기게 했다.

- 문항마다 Gemini 를 세 번 부른다. 운영 키가 무료 티어면 하루 한도를 운영과 나눠 쓴다
- 같은 `--seed`로 `--no-rerank`, `--rerank-min-score 5` 등을 바꿔 돌려 비교한다
- 결과는 JSONL 한 줄에 한 문항, 요약은 `*.summary.json`. 문항별 `pipeline_warnings`에 폴백·재순위
  실패 로그가 남는다. 요약의 `rerank_skipped`는 후보가 0~1개라 재순위를 부르지 않은 문항이다
