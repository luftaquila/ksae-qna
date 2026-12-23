# PitBot

KSAE(한국자동차공학회) 대학생 자작자동차대회 Q&A 게시판을 크롤링하여 벡터 DB에 저장하고, 이를 기반으로 질문에 답변하는 RAG 챗봇입니다.

## 주요 기능

- **Q&A 게시판 크롤링** — KSAE 자작자동차대회 Q&A 게시판의 질문/답변을 자동 수집
- **벡터 검색 기반 답변** — BGE-M3 임베딩 + Qdrant 벡터 DB로 질문과 관련된 기존 Q&A, 규정집, AARK 지식베이스 검색
- **고정 모델 라우팅** — 버전을 고정한 Gemini 체인(`gemini-helium` → `gemini-4-hydrogen` → `gemini-3.8-flash` → `gemini-3.6-flash` → `gemini-3-flash-preview` → `gemini-3.5-flash-lite`)을 순서대로 시도하고, 첫 토큰 전에 실패하거나 45초 안에 답이 시작되지 않으면 다음 모델로 전환
- **실시간 스트리밍** — SSE 기반 토큰 단위 스트리밍 응답
- **Google OAuth 인증** — 사용자 인증 및 질문당 이용권 1장 기반 사용량 관리
- **마이페이지 통계** — 누적 대화·질문·이용권 사용/환불 및 입력·출력·추론 토큰 확인
- **관리자 페이지** — 기간별 사용자 활동·답변 안정성·응답 속도·비용 통계, 사용자 관리, 월별 이용권 자동·즉시 충전 및 대화 기록 확인
- **MCP 서버** — AI 클라이언트(Claude Desktop 등)에서 직접 벡터 검색 가능

## 요구사항

- Python 3.12+
- [Qdrant](https://qdrant.tech/) 벡터 DB 인스턴스
- Google Cloud 프로젝트 (OAuth 클라이언트 + Gemini API 키)
- (선택) Anthropic API 키 — Claude 모델 사용 시

## 설치 및 실행

### Docker (권장)

```sh
cp .env.example .env
# .env 파일에 API 키 및 OAuth 정보 입력

docker compose up -d
```

Traefik 리버스 프록시 네트워크(`traefik`)가 사전에 구성되어 있어야 합니다. 독립 실행 시 `docker-compose.yml`에서 네트워크 설정을 수정하세요.

### 로컬 실행

```sh
pip install -r requirements.txt
cp .env.example .env
# .env 파일에 API 키 및 OAuth 정보 입력

python server.py
```

`http://localhost:8000`에서 접속 가능합니다.

> BGE-M3 임베딩 모델 첫 로딩 시 약 2GB 다운로드가 발생합니다.

관리자 설정의 `매월 기본 충전 이용권`은 기본 20입니다. 매월 1일(KST)에 잔액이
설정값보다 적은 사용자만 설정값까지 충전하며, `지금 충전`으로 같은 작업을 즉시 실행할 수 있습니다.
월 자동 충전은 월별 실행 이력으로 중복 지급을 방지합니다.

## 환경 변수

| 변수 | 필수 | 설명 |
|------|:----:|------|
| `QDRANT_URL` | O | Qdrant 서버 URL |
| `QDRANT_API_KEY` | O | Qdrant API 키 |
| `GOOGLE_API_KEY` | O | Google Gemini API 키 |
| `GOOGLE_CLIENT_ID` | O | Google OAuth 클라이언트 ID |
| `GOOGLE_CLIENT_SECRET` | O | Google OAuth 클라이언트 시크릿 |
| `ANTHROPIC_API_KEY` | | Anthropic API 키 (없으면 Claude 모델 비활성화) |
| `JWT_SECRET` | | JWT 서명 키 (미설정 시 자동 생성) |
| `ADMIN_EMAILS` | | 관리자 이메일 (쉼표 구분) |
| `HTTPS_ONLY` | | `true` 설정 시 Secure 쿠키 활성화 |
| `APP_VERSION` | | `/api/health`에 표시할 빌드 식별자 |

`/live`는 프로세스 생존 여부, `/ready`는 SQLite 연결만 확인합니다. Qdrant·모델 가용성은 `/api/health`에서 확인하며(문제가 있으면 `degraded`), 모델이 실제로 해결된 버전과 프롬프트 버전도 여기서 볼 수 있습니다.

## 데이터 파이프라인

Q&A 게시판 크롤링부터 벡터 DB 업로드까지의 파이프라인입니다.

```
크롤링 → 청킹 → 임베딩 → Qdrant 업로드
```

```sh
# 전체 파이프라인 (incremental — 신규 게시글만 처리)
python main.py

# 전체 재크롤링
python main.py --mode full

# 병렬 크롤링 워커 수 지정 (기본 5)
python main.py --workers 10

# 개별 스테이지 실행
python main.py crawl
python main.py chunk
python main.py embed
python main.py upload
```

크롤링 데이터는 `data/` 디렉토리에 저장됩니다.

### AARK 지식베이스

참가팀 익명 단톡방 18개월치 로그에서 추린 지식베이스(마크다운 문서 1개)를 별도 컬렉션으로 올립니다.
크롤링 단계가 없고 전용 청커(`src/kb_chunker.py`)를 쓰는 것 외에는 동일한 임베딩/업로드 스테이지를 공유합니다.

```sh
# 소스 문서를 data/raw/ 에 두고 전체 실행
python main.py kb --source data/raw/aark-kb.md --recreate

# 개별 스테이지
python main.py kb-chunk --source data/raw/aark-kb.md
python main.py kb-embed
python main.py kb-upload --recreate
```

문서 구조(장 > 절 > 항목)를 그대로 청크 단위로 삼고, 각 청크에 `[분야]`/`[주제]` 문맥 머리말과
신뢰도(합의됨/다수의견/단일제보/미해결)를 함께 저장합니다. 익명 채팅 출처라 `url`은 없습니다.

챗봇은 문서 종류의 고정 우선순위 대신 질문에 직접 답하는 정도로 문서를 재정렬합니다.
AARK는 신뢰도 필터 없이 전체 내용을 검색하며, 신뢰도는 합의 수준 표시에만 사용합니다.
Q&A는 실제 `[답변]`이 있는 청크만 생성 근거에 포함합니다.

### 2026 규정

KSAE 규정 게시판(`J_rule`)의 2026 규정 PDF를 대회 × 문서 유형별 컬렉션으로 올립니다.
기존 Q&A/KB와 같은 임베딩/업로드 스테이지를 재사용하지만, 청크 패스/페이로드만 다릅니다.

```sh
# 2026년 J_rule 전체 규정(차량기술/경기진행/심사/안전 등) 재수집 + 분류 + 적재
python main.py rules-2026 --year 2026 --recreate
```

개별 단계 실행:

```sh
python main.py rules-2026-crawl --year 2026   # J_rule 크롤링 + PDF 다운로드
python main.py rules-2026-chunk --year 2026   # 2026 규정 청크 생성
python main.py rules-2026-embed --year 2026   # 분류 컬렉션별 임베딩
python main.py rules-2026-upload --year 2026 --recreate  # 분류 컬렉션별 업로드
```

규정 임베딩 생성·비교 방법은 `docs/rules-embedding-workflow.md` 를 참고하세요.

### fsk-rules 규정집

[luftaquila/fsk-rules](https://github.com/luftaquila/fsk-rules)의 Formula Student Korea 규정집을 올립니다.
조항 번호(`T 3.2.1`)는 fsk-rules 빌드가 매기므로 Markdown 원문 대신 웹 빌드 결과를 읽습니다.

```sh
# fsk-rules 저장소: 올릴 릴리스 태그를 체크아웃하고 웹 빌드
git checkout 2027-preview-1 && npm ci && node tools/web.ts /tmp/fsk-rules-web

# 이 저장소: 청크 → 임베딩 → 업로드
python main.py --qdrant-url https://vectordb.luftaquila.io:443 --qdrant-api-key "$QDRANT_API_KEY" \
  rules-fsk --source /tmp/fsk-rules-web --tag 2027-preview-1 \
  --source-url https://github.com/luftaquila/fsk-rules/releases/download/2027-preview-1/fsk-rules-2027-preview-1.pdf
```

규정집은 문서 하나라 연도마다 컬렉션 하나(`ksae-rules-formula-<연도>-v2`)로 올립니다.
챗봇은 J_rule 규정 컬렉션만 검색하므로 이 컬렉션은 검색에 쓰이지 않습니다.

## MCP 서버

Claude Desktop 등 MCP를 지원하는 AI 클라이언트에서 벡터 DB를 직접 검색할 수 있습니다.

```sh
python mcp_server.py
```

stdin/stdout JSON-RPC 프로토콜로 통신합니다. Claude Desktop 설정 예시:

```json
{
  "mcpServers": {
    "ksae-qna": {
      "command": "python",
      "args": ["mcp_server.py"],
      "cwd": "/path/to/ksae-qna"
    }
  }
}
```

## 검색·답변 평가

`bench/`에 검색 비교와 답변 품질 평가 스크립트가 있습니다. 사용법과 측정 결과는 `bench/README.md`를 참고하세요.

```sh
# Q&A 게시판 공식 답변을 정답으로 실제 파이프라인을 채점 (원본 글은 검색에서 제외)
QDRANT_API_KEY=... GOOGLE_API_KEY=... \
python bench/answer_eval.py --n 20 --since 2022-01-01 --out bench/output/eval.jsonl
```

문항마다 Gemini를 세 번(답변·재순위·채점) 호출하므로 무료 티어 키에서는 `--n`을 작게 잡으세요. 컬렉션에 저장된 질문은 100토큰에서 잘려 있어서, 평가 스크립트는 문항마다 게시판 답글 페이지에서 원글 질문을 받아 옵니다(`--offline`이면 질문이 잘리지 않은 글만 사용).

## 프로젝트 구조

```
├── server.py           # FastAPI 웹 서버
├── main.py             # 데이터 파이프라인 CLI
├── mcp_server.py       # MCP 서버
├── src/
│   ├── auth.py         # 인증, DB, 크레딧 관리
│   ├── chat.py         # 벡터 검색 + LLM 스트리밍
│   ├── crawler.py      # KSAE 게시판 크롤러
│   ├── chunker.py      # 텍스트 청킹
│   ├── embedder.py     # BGE-M3 임베딩
│   └── uploader.py     # Qdrant 업로드
├── bench/              # 검색 비교·답변 품질 평가
├── static/             # 프론트엔드 (바닐라 JS)
├── data/               # 런타임 데이터 (.gitignore)
├── Dockerfile
└── docker-compose.yml
```
