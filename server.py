"""
FastAPI server for KSAE Q&A chatbot.
"""

import asyncio
import json
import logging
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager, suppress

logger = logging.getLogger(__name__)

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from src.auth import (
    PRIVACY_CONSENT_VERSION,
    add_message,
    admin_refill_credits_to_floor,
    apply_monthly_credit_refill,
    get_user_by_id,
    refund_credit,
    review_login_enabled,
    admin_get_messages,
    check_db_health,
    clear_auth_cookie,
    complete_chat_turn,
    create_chat_turn,
    create_jwt,
    create_session,
    deduct_credit,
    expire_credit_lots,
    delete_user_account,
    delete_session,
    get_all_site_settings,
    get_credit_validity_days,
    get_current_user,
    get_messages,
    get_monthly_refill_credits,
    get_history_messages,
    get_site_setting,
    live_credit_lots,
    get_admin_overview_stats,
    get_user_token_usage_by_model,
    get_or_create_review_user,
    get_or_create_user,
    get_user_by_google_id,
    get_session,
    get_transactions,
    get_user_usage_stats,
    init_admin_emails,
    init_db,
    init_oauth,
    init_site_settings,
    is_admin,
    is_unlimited_credits,
    list_all_sessions,
    list_sessions,
    oauth,
    set_auth_cookie,
    verify_review_credentials,
    set_site_setting,
    update_session_title,
)
from src.chat import (
    CHAT_CREDIT_COST,
    ROUTING_MODEL_KEYS,
    MODEL_CONFIG,
    PRIMARY_MODEL_KEY,
    PROMPT_VERSION,
    check_qdrant_health,
    get_collection_freshness,
    get_public_collections,
    get_all_models_admin,
    get_health_status,
    init_model_settings,
    init_resources,
    is_model_available,
    search_and_stream,
    set_model_admin_settings,
)
from src import admin as admin_ops
from src import payments

load_dotenv()


def _ensure_jwt_secret() -> str:
    """Return JWT_SECRET from env, auto-generating and persisting to .env if absent."""
    secret = os.environ.get("JWT_SECRET")
    if secret:
        return secret

    secret = secrets.token_hex(32)
    os.environ["JWT_SECRET"] = secret

    env_path = os.path.join(os.path.dirname(__file__) or ".", ".env")
    with open(env_path, "a", encoding="utf-8") as f:
        f.write(f"\nJWT_SECRET={secret}\n")

    print(f"Generated new JWT_SECRET and saved to .env")
    return secret


JWT_SECRET = _ensure_jwt_secret()


async def _hourly_maintenance_worker() -> None:
    """Hourly housekeeping: the KST month-start refill and stale order cleanup.

    Both want the same cadence and neither is urgent, so they share one loop
    rather than two timers racing to wake the process.
    """
    while True:
        try:
            expired = await asyncio.to_thread(payments.expire_stale_orders)
            if expired:
                logger.info("Marked %s abandoned payment orders as expired", expired)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Stale payment order cleanup failed")

        try:
            lapsed = await asyncio.to_thread(expire_credit_lots)
            if lapsed["credits"]:
                logger.info(
                    "Expired %s purchased credits across %s users",
                    lapsed["credits"],
                    lapsed["users"],
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Credit expiry sweep failed")

        try:
            result = await asyncio.to_thread(apply_monthly_credit_refill)
            if result["applied"]:
                logger.info(
                    "Monthly credit refill applied: period=%s target=%s users=%s credits=%s",
                    result["period"],
                    result["target_credits"],
                    result["affected_users"],
                    result["total_credits"],
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Monthly credit refill failed")

        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    init_oauth()
    init_admin_emails()
    init_site_settings()
    init_resources()
    init_model_settings()
    maintenance_task = asyncio.create_task(_hourly_maintenance_worker())
    try:
        yield
    finally:
        maintenance_task.cancel()
        with suppress(asyncio.CancelledError):
            await maintenance_task


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=JWT_SECRET,
    https_only=os.environ.get("HTTPS_ONLY", "").lower() in ("1", "true"),
)


@app.middleware("http")
async def fix_request_scheme(request: Request, call_next):
    """
    Ensure request.url_for uses https if the app is behind an HTTPS reverse proxy.
    """
    if request.headers.get("x-forwarded-proto") == "https":
        request.scope["scheme"] = "https"
    return await call_next(request)


# Prevent background LLM tasks from being garbage-collected
_background_tasks: set[asyncio.Task] = set()


class ChatRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    limit: int = Field(default=7, ge=1, le=20)
    session_id: int | None = None
    collections: list[str] | None = None


class SessionPatch(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)


class PaymentOrderRequest(BaseModel):
    # 상·하한은 payments.create_order 가 설정값으로 다시 검증한다.  여기서는
    # 터무니없는 값이 DB까지 내려가지 않게만 막는다.
    quantity: int = Field(..., ge=1, le=100000)


class PaymentCancelRequest(BaseModel):
    # 나이스페이 취소사유는 100자까지다.
    reason: str = Field(default="관리자 취소", min_length=1, max_length=100)


class ModelToggleRequest(BaseModel):
    enabled: bool


class SiteSettingsRequest(BaseModel):
    """보낸 필드만 저장한다.

    관리자 화면이 설정을 못 읽은 상태에서 저장하면 화면의 기본값이 실제 값을
    덮어쓴다. 무제한 모드는 기본값 False 가 켜진 모드를 몰래 끄기까지 했다.
    그래서 모든 필드를 선택으로 두고, 바꾼 필드만 받는다.
    """

    default_credits: int | None = Field(default=None, ge=0, le=10000)
    monthly_refill_credits: int | None = Field(default=None, ge=0, le=10000)
    low_credit_threshold: int | None = Field(default=None, ge=0, le=10000)
    unlimited_credits: bool | None = None
    credit_unit_price: int | None = Field(default=None, ge=1, le=1000000)
    credit_max_quantity: int | None = Field(default=None, ge=1, le=100000)
    # 상한 90일은 나이스페이 입점기준이다. 넘기면 심사에서 판매불가 판정을 받는다.
    credit_validity_days: int | None = Field(default=None, ge=1, le=90)
    payment_fee_rate: float | None = Field(default=None, ge=0, le=20)
    # null 을 보내면 환율을 지운다(비용을 달러로 표시).
    usd_krw_rate: float | None = Field(default=None, gt=0, le=100000)
    business: dict[str, str] | None = None


class CreditGrantRequest(BaseModel):
    amount: int = Field(..., ge=1, le=admin_ops.GRANT_MAX_AMOUNT)
    reason: str = Field(..., min_length=1, max_length=admin_ops.GRANT_REASON_MAX)


class PrivacyConsentRequest(BaseModel):
    privacy_consent: bool


class AccountDeleteRequest(BaseModel):
    confirmation: str = Field(..., max_length=20)


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
@app.get("/")
async def index():
    return FileResponse("static/index.html")


@app.get("/account")
async def account_page(request: Request):
    if not get_current_user(request):
        return RedirectResponse(url="/", status_code=302)
    return FileResponse("static/account.html")


# ---------------------------------------------------------------------------
# 심사용 로그인
# ---------------------------------------------------------------------------
# 나이스페이와 카드사가 "ID/PW, 2차 인증 없음, SNS 불가" 계정을 요구해서 만든
# 단일 경로다. 자격증명이 배포 환경에 없으면 404 — 평시에는 존재하지 않는다.
# 시도 제한은 프로세스 안에 둔다. 이 경로에 붙는 계정이 하나뿐이라 계정별
# 카운터가 필요 없고, 라우트 앞단에 Traefik rate-limit 도 이미 걸려 있다.
_REVIEW_ATTEMPT_WINDOW = 300
_REVIEW_ATTEMPT_LIMIT = 10
_review_attempts: list[float] = []


def _review_attempt_allowed() -> bool:
    now = time.time()
    _review_attempts[:] = [t for t in _review_attempts if now - t < _REVIEW_ATTEMPT_WINDOW]
    if len(_review_attempts) >= _REVIEW_ATTEMPT_LIMIT:
        return False
    _review_attempts.append(now)
    return True


@app.get("/review-login")
async def review_login_page():
    if not review_login_enabled():
        raise HTTPException(status_code=404)
    return FileResponse("static/review-login.html")


@app.post("/api/review-login")
async def review_login(request: Request):
    if not review_login_enabled():
        raise HTTPException(status_code=404)
    if not _review_attempt_allowed():
        raise HTTPException(status_code=429, detail="잠시 후 다시 시도해 주세요.")

    form = await request.form()
    login_id = str(form.get("login_id") or "")
    password = str(form.get("password") or "")
    if not verify_review_credentials(login_id, password):
        logger.warning("Review login rejected")
        return JSONResponse(
            {"error": "아이디 또는 비밀번호가 올바르지 않습니다."}, status_code=401
        )

    user = get_or_create_review_user()
    logger.info("Review login accepted for user %s", user["id"])
    response = JSONResponse({"ok": True})
    set_auth_cookie(response, create_jwt(user["id"]))
    return response


@app.get("/payments/result")
async def payment_result_page():
    """결제창이 돌려보낸 결과를 사람이 읽는 화면.  판정은 이미 서버에서 끝났다."""
    return FileResponse("static/payment-result.html")


@app.get("/policy")
async def policy_page():
    return FileResponse("static/policy.html")


# ---------------------------------------------------------------------------
# 검색엔진용 파일.  주소는 SITE_URL 과 같은 정식 주소로 적는다.
# ---------------------------------------------------------------------------
_CANONICAL_BASE = "https://ksae-qna.luftaquila.io"

_ROBOTS_TXT = f"""User-agent: *
Disallow: /api/
Disallow: /account
Disallow: /admin
Disallow: /signup/
Disallow: /payments/
Disallow: /review-login

Sitemap: {_CANONICAL_BASE}/sitemap.xml
"""

_SITEMAP_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{_CANONICAL_BASE}/</loc></url>
  <url><loc>{_CANONICAL_BASE}/policy</loc></url>
</urlset>
"""


@app.get("/robots.txt")
async def robots_txt():
    return PlainTextResponse(_ROBOTS_TXT)


@app.get("/sitemap.xml")
async def sitemap_xml():
    return Response(_SITEMAP_XML, media_type="application/xml")


@app.get("/favicon.ico")
async def favicon():
    return FileResponse("static/favicon.ico", media_type="image/x-icon")


# 네이버 IndexNow 의 key 파일.  사이트 루트의 <key>.txt 가 key 를 그대로 돌려주면 소유자로 본다.
_INDEXNOW_KEY = "a36cb18861a8af315c60d34412c80571"


@app.get(f"/{_INDEXNOW_KEY}.txt")
async def indexnow_key():
    return PlainTextResponse(_INDEXNOW_KEY)


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------
@app.get("/api/auth/login")
async def auth_login(request: Request):
    redirect_uri = request.url_for("auth_callback")
    if request.headers.get("x-forwarded-proto") == "https":
        redirect_uri = str(redirect_uri).replace("http://", "https://")
    return await oauth.google.authorize_redirect(request, redirect_uri)


@app.get("/api/auth/callback")
async def auth_callback(request: Request):
    token = await oauth.google.authorize_access_token(request)
    userinfo = token.get("userinfo")

    # 탈퇴한 계정도 신규와 같은 길을 간다. 방침의 보유 기간이 "탈퇴 시까지"라 예전 동의는
    # 끝났고, 재가입은 새 가입이다. 되살리는 것은 동의 라우트(signup_consent)의 일이다 —
    # 여기서 되살리면 동의 화면이 생략돼 탈퇴 후 재로그인이 곧바로 채팅으로 들어간다.
    existing_user = get_user_by_google_id(userinfo["sub"])
    if not existing_user or existing_user.get("deleted_at"):
        request.session["pending_signup"] = {
            "google_id": userinfo["sub"],
            "email": userinfo["email"],
            "name": userinfo.get("name", userinfo["email"]),
            "picture": userinfo.get("picture"),
            "expires_at": int(time.time()) + 600,
        }
        return RedirectResponse(url="/signup/consent", status_code=302)

    user = get_or_create_user(
        google_id=userinfo["sub"],
        email=userinfo["email"],
        name=userinfo.get("name", userinfo["email"]),
        picture=userinfo.get("picture"),
    )

    jwt_token = create_jwt(user["id"])
    response = RedirectResponse(url="/", status_code=302)
    set_auth_cookie(response, jwt_token)
    return response


def _pending_signup(request: Request) -> dict | None:
    pending = request.session.get("pending_signup")
    if not isinstance(pending, dict) or int(pending.get("expires_at", 0)) < int(time.time()):
        request.session.pop("pending_signup", None)
        return None
    required = ("google_id", "email", "name")
    return pending if all(pending.get(key) for key in required) else None


@app.get("/signup/consent")
async def signup_consent_page(request: Request):
    if get_current_user(request):
        return RedirectResponse(url="/", status_code=302)
    if not _pending_signup(request):
        return RedirectResponse(url="/", status_code=302)
    return FileResponse("static/signup.html")


@app.get("/api/auth/signup-pending")
async def signup_pending(request: Request):
    pending = _pending_signup(request)
    if not pending:
        return JSONResponse({"error": "가입 정보가 만료되었습니다. 다시 로그인해주세요."}, status_code=404)
    return {
        "name": pending["name"],
        "email": pending["email"],
        "picture": pending.get("picture"),
        "privacy_consent_version": PRIVACY_CONSENT_VERSION,
    }


@app.post("/api/auth/signup-consent")
async def signup_consent(body: PrivacyConsentRequest, request: Request):
    if not body.privacy_consent:
        return JSONResponse({"error": "필수 개인정보 수집·이용 동의가 필요합니다."}, status_code=400)
    pending = _pending_signup(request)
    if not pending:
        return JSONResponse({"error": "가입 정보가 만료되었습니다. 다시 로그인해주세요."}, status_code=404)

    user = get_or_create_user(
        google_id=pending["google_id"],
        email=pending["email"],
        name=pending["name"],
        picture=pending.get("picture"),
        privacy_consent_version=PRIVACY_CONSENT_VERSION,
    )
    request.session.pop("pending_signup", None)
    response = JSONResponse({"ok": True})
    set_auth_cookie(response, create_jwt(user["id"]))
    return response


@app.post("/api/auth/signup-cancel")
async def signup_cancel(request: Request):
    request.session.pop("pending_signup", None)
    return {"ok": True}


@app.post("/api/auth/logout")
async def auth_logout():
    response = JSONResponse({"ok": True})
    clear_auth_cookie(response)
    return response


# ---------------------------------------------------------------------------
# User / Credits
# ---------------------------------------------------------------------------
@app.get("/api/me")
async def me(request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"user": None}, status_code=200)
    low_threshold = 5
    try:
        low_threshold = max(0, int(get_site_setting("low_credit_threshold")))
    except (ValueError, TypeError):
        pass
    return {
        "user": {
            "id": user["id"],
            "email": user["email"],
            "name": user["name"],
            "picture": user["picture"],
            "credits": user["credits"],
            # 총 잔액 중 구매분. 기본 제공량(credits - paid_credits)과 나눠 보여준다.
            "paid_credits": user["paid_credits"],
            "is_admin": is_admin(request) is not None,
        },
        "low_credit_threshold": low_threshold,
        "unlimited_credits": is_unlimited_credits(),
    }


@app.delete("/api/account")
async def account_delete(body: AccountDeleteRequest, request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    if body.confirmation != "회원탈퇴":
        return JSONResponse({"error": "확인 문구를 정확히 입력해주세요."}, status_code=400)

    result = delete_user_account(user["id"])
    if result == "pending":
        return JSONResponse(
            {"error": "답변 생성이 끝난 뒤 다시 탈퇴해주세요."},
            status_code=409,
        )
    if result == "payment_pending":
        return JSONResponse(
            {"error": "진행 중인 결제가 끝난 뒤 다시 탈퇴해주세요."},
            status_code=409,
        )
    if result != "deleted":
        return JSONResponse({"error": "계정을 찾을 수 없습니다."}, status_code=404)
    response = JSONResponse({"ok": True})
    clear_auth_cookie(response)
    request.session.clear()
    return response


@app.get("/api/account/stats")
async def account_stats(request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    return {"stats": get_user_usage_stats(user["id"])}


# ---------------------------------------------------------------------------
# Payments (NicePay 결제창 서버승인 — src/payments.py)
# ---------------------------------------------------------------------------
def _site_base(request: Request) -> str:
    """returnUrl 은 절대 경로여야 한다.  SITE_URL 이 없으면 요청 기준으로 만든다."""
    configured = os.environ.get("SITE_URL", "").strip()
    return configured.rstrip("/") if configured else str(request.base_url).rstrip("/")


def _public_payment(row: dict) -> dict:
    """사용자에게 보이는 결제 내역.  거래키와 원문은 내보내지 않는다."""
    return {
        "order_id": row["order_id"],
        "goods_name": row["goods_name"],
        "quantity": row["quantity"],
        "amount": row["amount"],
        "status": row["status"],
        "method": row["method"],
        "created_at": row["created_at"],
        "approved_at": row["approved_at"],
        "cancelled_at": row["cancelled_at"],
        # 실패 사유는 본인 주문에 대한 안내문이라 그대로 보여준다.
        "fail_reason": row["fail_reason"],
    }


def _admin_payment(row: dict) -> dict:
    """관리자 화면용.  취소에 필요한 값까지 싣되 원문 JSON 은 뺀다."""
    return _public_payment(row) | {
        "user_id": row["user_id"],
        "user_email": row["user_email"],
        "unit_price": row["unit_price"],
        "tid": row["tid"],
        "granted": row["granted"],
        "reclaimed": row["reclaimed"],
        "cancel_reason": row["cancel_reason"],
    }


@app.get("/api/payments/config")
async def payments_config():
    return {"payment": payments.public_config()}


@app.post("/api/payments/orders")
async def payments_create_order(body: PaymentOrderRequest, request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    if not payments.is_configured():
        return JSONResponse({"error": "결제가 준비되지 않았습니다"}, status_code=503)

    try:
        order = payments.create_order(user["id"], user["email"], body.quantity)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    return {
        "order_id": order["order_id"],
        "amount": order["amount"],
        "quantity": order["quantity"],
        "goods_name": order["goods_name"],
        "client_id": payments.client_id(),
        "method": payments.PAY_METHOD,
        "return_url": f"{_site_base(request)}/api/payments/return",
        "buyer_name": user["name"],
        "buyer_email": user["email"],
    }


@app.post("/api/payments/return")
async def payments_return(request: Request):
    """결제창 인증 결과.  나이스페이 도메인에서 넘어오는 cross-site POST 라
    SameSite=Lax 인 로그인 쿠키가 실려 오지 않는다.  소유자 판단은 주문 행이 한다."""
    form = await request.form()
    fields = {key: value for key, value in form.items() if isinstance(value, str)}
    order_id, result = await payments.process_return(fields)

    query = f"?result={result}"
    if order_id:
        query += f"&order={order_id}"
    return RedirectResponse(url=f"/payments/result{query}", status_code=303)


@app.post("/api/payments/webhook")
async def payments_webhook(request: Request):
    """승인·취소 비동기 통보.  본문에 "OK" 가 없으면 나이스페이가 실패로 보고
    재전송하므로, 처리 중 예외는 삼키지 않고 그대로 5xx 로 흘려 재전송을 받는다."""
    payload = await request.json()
    if isinstance(payload, dict):
        await asyncio.to_thread(payments.process_webhook, payload)
    return PlainTextResponse("OK", media_type="text/html; charset=utf-8")


@app.get("/api/payments")
async def payments_list(request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    return {"payments": [_public_payment(row) for row in payments.list_orders(user["id"])]}


@app.get("/api/policy")
async def policy_info():
    return {"business": payments.business_info(), "payment": payments.public_config()}


@app.get("/api/transactions")
async def transactions(request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    # 구매분은 만료되므로, 잔량만 보여주면 사용자가 언제 사라지는지 알 수 없다.
    return {
        "transactions": get_transactions(user["id"], public_view=True),
        "credit_lots": live_credit_lots(user["id"]),
    }


# ---------------------------------------------------------------------------
# Session routes
# ---------------------------------------------------------------------------
@app.get("/api/sessions")
async def sessions_list(request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    return {"sessions": list_sessions(user["id"])}


@app.post("/api/sessions")
async def sessions_create(request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    session = create_session(user["id"])
    return {"session": session}


@app.get("/api/sessions/{session_id}/messages")
async def sessions_messages(session_id: int, request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    session = get_session(session_id, user["id"])
    if not session:
        return JSONResponse({"error": "세션을 찾을 수 없습니다"}, status_code=404)
    return {"messages": get_messages(session_id)}


@app.delete("/api/sessions/{session_id}")
async def sessions_delete(session_id: int, request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    if not delete_session(session_id, user["id"]):
        return JSONResponse({"error": "세션을 찾을 수 없습니다"}, status_code=404)
    return {"ok": True}


@app.patch("/api/sessions/{session_id}")
async def sessions_update(session_id: int, body: SessionPatch, request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    if not update_session_title(session_id, user["id"], body.title):
        return JSONResponse({"error": "세션을 찾을 수 없습니다"}, status_code=404)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Chat (with auth + credit check + session persistence)
# ---------------------------------------------------------------------------
@app.get("/api/collections")
async def collections_list():
    """검색 소스 목록. 프론트엔드 칩·안내문은 이 응답으로 렌더된다."""
    return {"collections": get_public_collections()}


# 답변 끝의 "\n\n---\n*…*" 는 오류·중단 안내다(아래 consume_llm 과 chat._FINISH_NOTICE).
# 대화 기록에 남기면 다음 질문에서 모델이 그 안내를 자기 답의 일부로 읽는다.
_STATUS_NOTICE_TAIL = re.compile(r"\n+---\n\*[^*\n]+\*\s*$")


def _without_status_notices(text: str) -> str:
    while True:
        stripped = _STATUS_NOTICE_TAIL.sub("", text)
        if stripped == text:
            return text.rstrip()
        text = stripped


@app.post("/api/chat")
async def chat(request: Request, req: ChatRequest):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)

    # Model routing is server-owned: MODEL_CHAIN is tried in order (Flash, the
    # previous Flash, Flash-Lite). Client payloads cannot select or price a model.
    if not any(is_model_available(key) for key in ROUTING_MODEL_KEYS):
        return JSONResponse({"error": "답변 모델을 현재 사용할 수 없습니다."}, status_code=503)

    invalid_collections = set()
    if req.collections:
        public_collections = {entry["key"] for entry in get_public_collections()}
        invalid_collections = set(req.collections) - public_collections
    if invalid_collections:
        return JSONResponse({"error": "지원하지 않는 검색 소스가 포함되어 있습니다"}, status_code=400)
    # Validate ownership before charging.  Previously a stale/foreign session
    # returned 404 only after consuming the user's credits.
    session_id = req.session_id
    session = None
    if session_id:
        session = get_session(session_id, user["id"])
        if not session:
            return JSONResponse({"error": "세션을 찾을 수 없습니다"}, status_code=404)

    credits_needed = CHAT_CREDIT_COST
    if not deduct_credit(user["id"], credits_needed, "질문"):
        return JSONResponse({"error": "이용권이 부족합니다"}, status_code=402)

    try:
        if session is None:
            session = create_session(user["id"], req.query[:50])
            session_id = session["id"]

        history = []
        if req.session_id:
            for msg in get_history_messages(session_id):
                content = msg["content"]
                if msg["role"] == "assistant":
                    content = _without_status_notices(content)
                history.append({"role": msg["role"], "content": content})

        turn_id = uuid.uuid4().hex
        user_message = add_message(session_id, "user", req.query, turn_id=turn_id)
        create_chat_turn(
            turn_id,
            session_id,
            user_message["id"],
            req.query,
            PRIMARY_MODEL_KEY,
            collections=json.dumps(req.collections, ensure_ascii=False) if req.collections else None,
            category=None,
            competition=None,
            confidence=None,
            prompt_version=PROMPT_VERSION,
        )
        if req.session_id and session["title"] == "새 대화":
            update_session_title(session_id, user["id"], req.query[:50])
    except Exception:
        logger.exception("Failed to initialize chat turn")
        refund_credit(user["id"], credits_needed, "요청 저장 실패 환불")
        return JSONResponse({"error": "질문을 저장하지 못했습니다. 다시 시도해주세요."}, status_code=500)

    updated_user = get_user_by_id(user["id"])
    remaining = updated_user["credits"] if updated_user else 0

    # Decouple LLM consumption from client delivery via a queue.
    # If the client disconnects, the LLM task keeps running in the background
    # so the full response is persisted and visible when the user returns.
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def consume_llm():
        full_text = ""
        sources_json = None
        source_ids_json = None
        input_tokens = None
        output_tokens = None
        thinking_tokens = None
        has_error = False
        has_fallback = False
        # 체인을 어디까지 내려갔는지.  순서를 지키고 중복은 넣지 않는다.
        attempted_models: list[str] = []
        model_text_emitted = False
        rewritten_query = None
        resolved_model = None
        resolved_model_id = None
        finish_reason = None
        competition = None
        retrieval_status = "pending"
        retrieval_ms = None
        rerank_ms = None
        first_token_ms = None
        error_provider = None
        error_code = None
        error_message = None
        started_at = time.monotonic()
        generation_started_at = None

        def parse_event(event: str) -> tuple[str | None, object | None]:
            event_type = None
            data_parts = []
            for line in event.splitlines():
                if line.startswith("event: "):
                    event_type = line[7:]
                elif line.startswith("data: "):
                    data_parts.append(line[6:])
            if not data_parts:
                return event_type, None
            raw = "\n".join(data_parts)
            try:
                return event_type, json.loads(raw)
            except json.JSONDecodeError:
                return event_type, raw

        try:
            async for event in search_and_stream(
                req.query,
                req.limit,
                min_score=0.5,
                history=history,
                collections=req.collections,
                category=None,
                competition=None,
            ):
                event_type, payload = parse_event(event)

                if event_type == "error":
                    has_error = True
                    details = payload if isinstance(payload, dict) else {}
                    error_provider = str(details.get("provider") or "application")
                    error_code = str(details.get("code") or "stream_error")
                    error_message = str(details.get("message") or payload or "unknown error")[:1000]
                    user_message = str(details.get("user_message") or "답변 생성 중 오류가 발생했습니다.")
                    display = user_message if not full_text else f"\n\n---\n*{user_message}*"
                    full_text += display
                    await queue.put(f"event: token\ndata: {json.dumps(display, ensure_ascii=False)}\n\n")
                elif event_type in {"rewrite", "sources", "retrieval", "token"}:
                    await queue.put(event)

                if event_type == "sources" and isinstance(payload, list):
                    sources_json = json.dumps(payload, ensure_ascii=False)
                    source_ids_json = json.dumps(
                        [source.get("source_key") for source in payload if source.get("source_key")],
                        ensure_ascii=False,
                    )
                elif event_type == "token" and isinstance(payload, str):
                    model_text_emitted = True
                    if first_token_ms is None:
                        first_token_ms = round((time.monotonic() - started_at) * 1000)
                    full_text += payload
                elif event_type == "usage" and isinstance(payload, dict):
                    input_tokens = payload.get("input_tokens")
                    output_tokens = payload.get("output_tokens")
                    thinking_tokens = payload.get("thinking_tokens")
                    resolved_model = payload.get("resolved_model") or resolved_model
                    resolved_model_id = payload.get("resolved_model_id") or resolved_model_id
                    finish_reason = payload.get("finish_reason")
                elif event_type == "rewrite" and isinstance(payload, str):
                    rewritten_query = payload
                elif event_type == "retrieval" and isinstance(payload, dict):
                    retrieval_status = str(payload.get("status") or "unknown")
                    retrieval_ms = payload.get("retrieval_ms")
                    rerank_ms = payload.get("rerank_ms")
                    competition = payload.get("competition") or competition
                    generation_started_at = time.monotonic()
                elif event_type == "model" and isinstance(payload, dict):
                    resolved_model = payload.get("resolved_model") or resolved_model
                    resolved_model_id = payload.get("resolved_model_id") or resolved_model_id
                    if resolved_model and resolved_model not in attempted_models:
                        attempted_models.append(resolved_model)
                elif event_type == "fallback" and isinstance(payload, dict):
                    has_fallback = True
                    reason = payload.get("reason") if isinstance(payload.get("reason"), dict) else {}
                    error_provider = str(reason.get("provider") or "model")
                    error_code = str(reason.get("code") or "fallback")
                    error_message = str(reason.get("message") or "primary model failed; fallback used")[:1000]
                    for key in (payload.get("from"), payload.get("to")):
                        if key and key not in attempted_models:
                            attempted_models.append(str(key))
                    # 내려갔다는 것은 앞 후보가 이 턴의 답이 아니라는 뜻이다.  비워서
                    # 다음 후보가 채우게 하고, 아무도 답하지 못하면 NULL 로 남는다.
                    resolved_model = None
                    resolved_model_id = None
        except Exception as exc:
            logger.exception("LLM streaming error in background task")
            has_error = True
            error_provider = "application"
            error_code = "internal_error"
            error_message = str(exc)[:1000]
            if not full_text:
                full_text = "답변 생성 중 내부 오류가 발생했습니다. 이용권은 환불되었습니다."
                await queue.put(f"event: token\ndata: {json.dumps(full_text, ensure_ascii=False)}\n\n")
        finally:
            credit_refunded = False
            if has_error:
                credit_refunded = refund_credit(user["id"], credits_needed, "오류 환불")

            total_ms = round((time.monotonic() - started_at) * 1000)
            generation_ms = (
                round((time.monotonic() - generation_started_at) * 1000)
                if generation_started_at is not None
                else None
            )
            status = "partial_error" if has_error and model_text_emitted else "error" if has_error else "success_fallback" if has_fallback else "success"
            assistant_message = None
            try:
                assistant_message = add_message(
                    session_id,
                    "assistant",
                    full_text,
                    sources_json,
                    input_tokens,
                    output_tokens,
                    thinking_tokens,
                    # 모르면 NULL 로 남긴다.  primary 로 채워 넣으면 오류 턴 전부가
                    # primary 사용 실적으로 집계돼 통계가 거짓이 된다.
                    model=resolved_model,
                    rewritten_query=rewritten_query,
                    turn_id=turn_id,
                )
                complete_chat_turn(
                    turn_id,
                    assistant_message_id=assistant_message["id"],
                    resolved_model=resolved_model,
                    resolved_model_id=resolved_model_id,
                    attempted_models=(
                        json.dumps(attempted_models, ensure_ascii=False)
                        if attempted_models
                        else None
                    ),
                    rewritten_query=rewritten_query,
                    competition=competition,
                    source_ids=source_ids_json,
                    retrieval_status=retrieval_status,
                    status=status,
                    error_provider=error_provider,
                    error_code=error_code,
                    error_message=error_message,
                    finish_reason=finish_reason,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    thinking_tokens=thinking_tokens,
                    retrieval_ms=retrieval_ms,
                    rerank_ms=rerank_ms,
                    first_token_ms=first_token_ms,
                    generation_ms=generation_ms,
                    total_ms=total_ms,
                    credit_refunded=credit_refunded,
                )
            except Exception:
                logger.exception("Failed to persist completed chat turn %s", turn_id)

            balance = get_user_by_id(user["id"])
            if balance:
                await queue.put(f"event: credits\ndata: {json.dumps({'remaining': balance['credits']})}\n\n")
            await queue.put(f"event: session\ndata: {json.dumps({'session_id': session_id})}\n\n")
            await queue.put("event: done\ndata: {}\n\n")
            await queue.put(None)  # sentinel: stream finished

    task = asyncio.create_task(consume_llm())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)

    async def sse_generator():
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
        except (asyncio.CancelledError, GeneratorExit):
            # Client disconnected — LLM task continues in background
            pass

    return StreamingResponse(
        sse_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Credits-Remaining": str(remaining),
        },
    )


@app.get("/live")
async def live():
    return {"status": "ok"}


@app.get("/ready")
async def ready():
    """Readiness gates only on what every route needs: the database.

    It used to require Qdrant and a model too, so a Qdrant restart took the
    whole site out of the Service — login and the payment return and webhook
    included — and a slow Qdrant made the probe itself time out.  Qdrant and
    model state are reported by /api/health instead; the chat route answers
    their failures on its own.
    """
    database = await asyncio.to_thread(check_db_health)
    return JSONResponse(
        {"status": "ready" if database else "not_ready", "database": database},
        status_code=200 if database else 503,
    )


@app.get("/api/health")
async def health():
    health_status = await asyncio.to_thread(get_health_status)
    database = await asyncio.to_thread(check_db_health)
    healthy = database and health_status["qdrant"] and health_status["any_model_available"]
    return {"status": "ok" if healthy else "degraded", "database": database, **health_status}


# ---------------------------------------------------------------------------
# Admin routes
# ---------------------------------------------------------------------------
@app.get("/admin")
async def admin_page(request: Request):
    user = is_admin(request)
    if not user:
        return RedirectResponse(url="/", status_code=302)
    return FileResponse("static/admin.html")


@app.get("/api/admin/check")
async def admin_check(request: Request):
    user = is_admin(request)
    if not user:
        return JSONResponse({"admin": False}, status_code=403)
    return {"admin": True, "email": user["email"]}


_PERIOD_DAYS = {"7d": 7, "30d": 30, "all": None}
_ADMIN_REQUIRED = {"error": "관리자 권한이 필요합니다"}


def _token_cost_usd(
    model: str | None, input_tokens: int, output_tokens: int, thinking_tokens: int
) -> float:
    """기록된 토큰 수 x MODEL_CONFIG 단가(USD / 1M 토큰).

    모델이 비어 있거나 모르는 키면 기본 모델 단가로 계산한다 — 운영 현황이
    예전부터 쓰던 기준이다.
    """
    config = MODEL_CONFIG.get(model or "") or MODEL_CONFIG.get(PRIMARY_MODEL_KEY)
    if not config:
        return 0.0
    pricing = config["pricing"]
    return (
        (input_tokens or 0) * pricing["input"]
        + (output_tokens or 0) * pricing["output"]
        + (thinking_tokens or 0) * pricing["thinking"]
    ) / 1_000_000


@app.get("/api/admin/users")
async def admin_users(request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    period = request.query_params.get("period", "30d")
    if period not in _PERIOD_DAYS:
        return JSONResponse({"error": "조회 기간이 올바르지 않습니다"}, status_code=400)
    users = admin_ops.list_users_for_admin(_PERIOD_DAYS[period])
    for user in users:
        user["cost_usd"] = round(
            sum(
                _token_cost_usd(
                    usage["model"],
                    usage["input_tokens"],
                    usage["output_tokens"],
                    usage["thinking_tokens"],
                )
                for usage in user["model_usage"]
            ),
            6,
        )
    return {"users": users, "period": period}


@app.get("/api/admin/overview")
async def admin_overview(request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    period = request.query_params.get("period", "30d")
    if period not in _PERIOD_DAYS:
        return JSONResponse({"error": "조회 기간이 올바르지 않습니다"}, status_code=400)
    try:
        low_threshold = max(0, int(get_site_setting("low_credit_threshold")))
    except (TypeError, ValueError):
        low_threshold = 5
    overview = get_admin_overview_stats(
        _PERIOD_DAYS[period],
        low_credit_threshold=low_threshold,
    )
    total_cost = 0.0
    for usage in overview["models"]:
        cost = _token_cost_usd(
            usage["model"],
            usage["input_tokens"],
            usage["output_tokens"],
            usage["thinking_tokens"],
        )
        usage["label"] = MODEL_CONFIG[usage["model"]]["label"] if usage["model"] in MODEL_CONFIG else "미기록 모델"
        usage["estimated_cost_usd"] = round(cost, 6)
        total_cost += cost
    overview["tokens"]["estimated_cost_usd"] = round(total_cost, 6)
    overview["period"] = period
    return {"overview": overview}


@app.get("/api/admin/attention")
async def admin_attention(request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    qdrant_ok = await asyncio.to_thread(check_qdrant_health)
    items = admin_ops.get_attention_items(
        unlimited=is_unlimited_credits(),
        models=get_all_models_admin() or [],
        payments_configured=payments.is_configured(),
        qdrant_ok=qdrant_ok,
    )
    return {"items": items}


@app.get("/api/admin/revenue")
async def admin_revenue(request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    return {"revenue": admin_ops.get_revenue_stats(_token_cost_usd)}


@app.get("/api/admin/freshness")
async def admin_freshness(request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    force = request.query_params.get("refresh") == "1"
    search = await asyncio.to_thread(get_collection_freshness, force)
    return {"search": search, "crawl": admin_ops.read_crawl_meta()}


@app.get("/api/admin/users/{user_id}/detail")
async def admin_user_detail(user_id: int, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    detail = admin_ops.get_user_admin_detail(user_id)
    if detail is None:
        return JSONResponse({"error": "사용자를 찾을 수 없습니다"}, status_code=404)
    return detail


@app.post("/api/admin/users/{user_id}/grants")
async def admin_grant_credits(user_id: int, body: CreditGrantRequest, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    try:
        result = admin_ops.grant_free_credits(user_id, body.amount, body.reason)
    except ValueError:
        return JSONResponse({"error": "지급 수량과 사유를 확인해주세요"}, status_code=400)
    if result is None:
        return JSONResponse({"error": "사용자를 찾을 수 없습니다"}, status_code=404)
    return {"ok": True, **result}


_REVOKE_ERRORS = {
    "not_found": (404, "지급 기록을 찾을 수 없습니다"),
    "already_revoked": (409, "이미 회수한 지급입니다"),
    "no_free_balance": (409, "회수할 무료 잔액이 없습니다"),
}


@app.post("/api/admin/grants/{grant_id}/revoke")
async def admin_revoke_grant(grant_id: int, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    result = admin_ops.revoke_credit_grant(grant_id)
    if not result["ok"]:
        status_code, message = _REVOKE_ERRORS[result["code"]]
        return JSONResponse({"error": message, "code": result["code"]}, status_code=status_code)
    return result


@app.post("/api/admin/credits/grant-all")
async def admin_grant_all(body: CreditGrantRequest, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    try:
        result = admin_ops.grant_free_credits_to_all(body.amount, body.reason)
    except ValueError:
        return JSONResponse({"error": "지급 수량과 사유를 확인해주세요"}, status_code=400)
    return {"ok": True, **result}


@app.post("/api/admin/credits/monthly-refill")
async def admin_monthly_refill_now(request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    result = admin_refill_credits_to_floor(get_monthly_refill_credits())
    return {"ok": True, **result}


@app.get("/api/admin/users/{user_id}/token-usage")
async def admin_user_token_usage(user_id: int, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    return {"usage": get_user_token_usage_by_model(user_id)}


@app.get("/api/admin/users/{user_id}/transactions")
async def admin_user_transactions(user_id: int, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    return {"transactions": get_transactions(user_id, limit=100)}


@app.get("/api/admin/sessions")
async def admin_all_sessions(request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    return {"sessions": list_all_sessions()}


@app.get("/api/admin/users/{user_id}/sessions")
async def admin_user_sessions(user_id: int, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    return {"sessions": list_all_sessions(user_id)}


@app.get("/api/admin/sessions/{session_id}/messages")
async def admin_session_messages(session_id: int, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    return {"messages": admin_get_messages(session_id)}


@app.get("/api/admin/models")
async def admin_models_list(request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    # 대화 기록의 모델 이름과 메시지별 비용을 화면이 따로 들고 있지 않도록
    # 라우팅에서 빠진 과거 키까지 이름과 단가를 함께 보낸다.
    catalog = {
        key: {"label": config["label"], "pricing": config["pricing"]}
        for key, config in MODEL_CONFIG.items()
    }
    return {"models": get_all_models_admin(), "catalog": catalog, "primary": PRIMARY_MODEL_KEY}


@app.get("/api/admin/turns")
async def admin_turns_list(
    request: Request,
    limit: int = 100,
    offset: int = 0,
    status: str = "",
    retrieval: str = "",
    date_from: str = "",
    date_to: str = "",
):
    """질문 처리 기록. status=problem 은 오류·부분 오류·폴백을 함께 본다."""
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    try:
        result = admin_ops.list_turn_log(
            status=status,
            retrieval=retrieval,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
    except ValueError:
        return JSONResponse({"error": "조회 조건이 올바르지 않습니다"}, status_code=400)
    return result


@app.patch("/api/admin/models/{model_key}")
async def admin_toggle_model(model_key: str, body: ModelToggleRequest, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    if model_key not in ROUTING_MODEL_KEYS:
        return JSONResponse({"error": "존재하지 않는 모델입니다"}, status_code=404)
    set_model_admin_settings(model_key, body.enabled)
    return {"ok": True, "model_key": model_key, "enabled": body.enabled}


@app.get("/api/admin/settings")
async def admin_get_settings(request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    return {"settings": get_all_site_settings()}


_INT_SETTINGS = (
    "default_credits",
    "monthly_refill_credits",
    "low_credit_threshold",
    "credit_unit_price",
    "credit_max_quantity",
    "credit_validity_days",
)


@app.patch("/api/admin/settings")
async def admin_update_settings(body: SiteSettingsRequest, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    sent = body.model_fields_set
    saved: list[str] = []
    for key in _INT_SETTINGS:
        value = getattr(body, key)
        if key in sent and value is not None:
            set_site_setting(key, str(value))
            saved.append(key)
    if "unlimited_credits" in sent and body.unlimited_credits is not None:
        set_site_setting("unlimited_credits", str(body.unlimited_credits).lower())
        saved.append("unlimited_credits")
    if "payment_fee_rate" in sent and body.payment_fee_rate is not None:
        set_site_setting("payment_fee_rate", f"{body.payment_fee_rate:g}")
        saved.append("payment_fee_rate")
    if "usd_krw_rate" in sent:
        rate = body.usd_krw_rate
        set_site_setting("usd_krw_rate", "" if rate is None else f"{rate:g}")
        saved.append("usd_krw_rate")
    if body.business is not None:
        for key, value in body.business.items():
            if key in payments.BUSINESS_SETTING_KEYS:
                set_site_setting(key, str(value).strip()[:200])
                saved.append(key)
    return {"ok": True, "saved": saved, "settings": get_all_site_settings()}


def _admin_payment_detail(row: dict) -> dict:
    return _admin_payment(row) | {
        "lot_quantity": row.get("lot_quantity"),
        "lot_remaining": row.get("lot_remaining"),
        "lot_expires_at": row.get("lot_expires_at"),
        "reclaimable": admin_ops.reclaimable_credits(row),
        "refund": admin_ops.refund_eligibility(row),
    }


@app.get("/api/admin/payments")
async def admin_payments(request: Request, q: str = "", status: str = ""):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    try:
        rows = admin_ops.search_orders(q, status, limit=200)
    except ValueError:
        return JSONResponse({"error": "조회 조건이 올바르지 않습니다"}, status_code=400)
    return {"payments": [_admin_payment_detail(row) for row in rows]}


@app.get("/api/admin/payments/{order_id}")
async def admin_payment_detail(order_id: str, request: Request):
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    row = admin_ops.get_order_with_lot(order_id)
    if row is None:
        return JSONResponse({"error": "주문을 찾을 수 없습니다"}, status_code=404)
    return {"payment": _admin_payment_detail(row)}


@app.post("/api/admin/payments/{order_id}/cancel")
async def admin_payment_cancel(
    order_id: str, body: PaymentCancelRequest, request: Request
):
    """전액 취소.  나이스페이 취소가 성립한 뒤에만 이용권을 회수한다.

    환불규정(7일·미사용) 밖의 주문도 막지는 않는다. 탈퇴로 지급되지 못한 주문처럼
    관리자가 예외로 처리해야 하는 경우가 있어서, 판정은 화면에서 보여준다.
    """
    if not is_admin(request):
        return JSONResponse(_ADMIN_REQUIRED, status_code=403)
    result = await payments.admin_cancel(order_id, body.reason)
    if not result["ok"]:
        return JSONResponse({"error": result["error"]}, status_code=400)
    return result


app.mount("/static", StaticFiles(directory="static"), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
