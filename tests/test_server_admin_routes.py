"""관리자 API 회귀 테스트.

설정 저장이 보낸 필드만 바꾸는지, 잔액을 덮어쓰던 경로가 사라졌는지, 새 지급·
조회 경로가 관리자에게만 열리는지를 본다.

src.chat 을 가짜 모듈로 바꿔 끼우므로 파일 이름이 test_chat_quality.py 보다 뒤에
정렬돼야 한다. 앞에 오면 그 테스트가 진짜 chat 대신 가짜를 import 한다.
"""

from __future__ import annotations

import asyncio
import os
import sys
import types

os.environ.setdefault("JWT_SECRET", "test-jwt-secret")

_chat_stub = types.ModuleType("src.chat")
_chat_stub.CHAT_CREDIT_COST = 1
_chat_stub.ROUTING_MODEL_KEYS = ("primary", "fallback")
_chat_stub.MODEL_CONFIG = {}
_chat_stub.PRIMARY_MODEL_KEY = "primary"
_chat_stub.PROMPT_VERSION = "test"
for _name in (
    "check_qdrant_health",
    "get_collection_freshness",
    "get_public_collections",
    "get_all_models_admin",
    "get_health_status",
    "init_model_settings",
    "init_resources",
    "is_model_available",
    "search_and_stream",
    "set_model_admin_settings",
):
    setattr(_chat_stub, _name, lambda *args, **kwargs: None)
sys.modules.setdefault("src.chat", _chat_stub)

import httpx  # noqa: E402
import pytest  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402
from src import auth  # noqa: E402

ADMIN_EMAIL = "admin@example.com"


@pytest.fixture
def ids(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "DB_PATH", str(tmp_path / "admin-routes.db"))
    monkeypatch.setattr(auth, "ADMIN_EMAILS", {ADMIN_EMAIL})
    auth.init_db()
    auth.init_site_settings()
    conn = auth._get_conn()
    admin_id = conn.execute(
        "INSERT INTO users (google_id, email, name, credits) VALUES ('g-admin', ?, 'admin', 0)",
        (ADMIN_EMAIL,),
    ).lastrowid
    user_id = conn.execute(
        "INSERT INTO users (google_id, email, name, credits, paid_credits) VALUES ('g-user', 'user@example.com', 'user', 12, 10)"
    ).lastrowid
    conn.commit()
    conn.close()
    return {"admin": admin_id, "user": user_id}


def _call(method: str, path: str, user_id: int, json=None) -> httpx.Response:
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="https://ksae-qna.test",
            cookies={auth.COOKIE_NAME: auth.create_jwt(user_id)},
        ) as client:
            return await client.request(method, path, json=json)

    return asyncio.run(run())


def _balance(user_id: int) -> tuple[int, int]:
    conn = auth._get_conn()
    row = conn.execute("SELECT credits, paid_credits FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    return int(row["credits"]), int(row["paid_credits"])


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/api/admin/attention"),
        ("GET", "/api/admin/revenue"),
        ("GET", "/api/admin/freshness"),
        ("GET", "/api/admin/turns"),
        ("GET", "/api/admin/users"),
        ("GET", "/api/admin/users/1/detail"),
        ("POST", "/api/admin/users/1/grants"),
        ("POST", "/api/admin/grants/1/revoke"),
        ("POST", "/api/admin/credits/grant-all"),
        ("GET", "/api/admin/payments/ORDER"),
        ("PATCH", "/api/admin/settings"),
    ],
)
def test_admin_routes_refuse_ordinary_users(ids, method, path):
    body = {"amount": 1, "reason": "x"} if method == "POST" else ({} if method == "PATCH" else None)
    response = _call(method, path, ids["user"], json=body)
    assert response.status_code == 403


def test_a_partial_settings_save_leaves_every_other_value_alone(ids):
    auth.set_site_setting("unlimited_credits", "true")
    auth.set_site_setting("default_credits", "30")

    response = _call("PATCH", "/api/admin/settings", ids["admin"], json={"monthly_refill_credits": 24})

    assert response.status_code == 200
    assert response.json()["saved"] == ["monthly_refill_credits"]
    settings = auth.get_all_site_settings()
    assert settings["monthly_refill_credits"] == "24"
    # 예전에는 빠진 필드가 기본값으로 채워져 무제한 모드가 꺼지고 기본 제공량이 바뀌었다.
    assert settings["unlimited_credits"] == "true"
    assert settings["default_credits"] == "30"


def test_an_invalid_settings_value_is_rejected_without_saving(ids):
    before = auth.get_all_site_settings()
    response = _call("PATCH", "/api/admin/settings", ids["admin"], json={"credit_validity_days": 91})
    assert response.status_code == 422
    assert auth.get_all_site_settings() == before


def test_rates_can_be_set_and_the_exchange_rate_cleared(ids):
    response = _call(
        "PATCH", "/api/admin/settings", ids["admin"], json={"payment_fee_rate": 3.3, "usd_krw_rate": 1400}
    )
    assert response.status_code == 200
    assert auth.get_site_setting("payment_fee_rate") == "3.3"
    assert auth.get_site_setting("usd_krw_rate") == "1400"

    _call("PATCH", "/api/admin/settings", ids["admin"], json={"usd_krw_rate": None})
    assert auth.get_site_setting("usd_krw_rate") == ""
    assert _call("PATCH", "/api/admin/settings", ids["admin"], json={"usd_krw_rate": 0}).status_code == 422


def test_business_fields_save_one_at_a_time(ids):
    auth.set_site_setting("biz_tel", "010-0000-0000")
    response = _call("PATCH", "/api/admin/settings", ids["admin"], json={"business": {"biz_name": " 상호 ", "bogus": "x"}})
    assert response.json()["saved"] == ["biz_name"]
    assert auth.get_site_setting("biz_name") == "상호"
    assert auth.get_site_setting("biz_tel") == "010-0000-0000"


def test_the_absolute_overwrite_routes_are_gone(ids):
    assert _call("PATCH", f"/api/admin/users/{ids['user']}/credits", ids["admin"], json={"credits": 0}).status_code in (404, 405)
    assert _call("POST", "/api/admin/credits/bulk", ids["admin"], json={"credits": 0}).status_code in (404, 405)
    assert _balance(ids["user"]) == (12, 10)


def test_grant_and_revoke_through_the_api(ids):
    granted = _call("POST", f"/api/admin/users/{ids['user']}/grants", ids["admin"], json={"amount": 5, "reason": "보상"})
    assert granted.status_code == 200
    assert _balance(ids["user"]) == (17, 10)

    blank = _call("POST", f"/api/admin/users/{ids['user']}/grants", ids["admin"], json={"amount": 5, "reason": "   "})
    assert blank.status_code == 400

    grant_id = granted.json()["grant_id"]
    revoked = _call("POST", f"/api/admin/grants/{grant_id}/revoke", ids["admin"])
    assert revoked.status_code == 200 and revoked.json()["revoked"] == 5
    again = _call("POST", f"/api/admin/grants/{grant_id}/revoke", ids["admin"])
    assert again.status_code == 409

    everyone = _call("POST", "/api/admin/credits/grant-all", ids["admin"], json={"amount": 2, "reason": "점검"})
    assert everyone.json()["affected_users"] == 2

    detail = _call("GET", f"/api/admin/users/{ids['user']}/detail", ids["admin"]).json()
    assert [g["reason"] for g in detail["grants"]] == ["점검", "보상"]


def test_read_only_admin_views_answer(ids):
    users = _call("GET", "/api/admin/users?period=7d", ids["admin"])
    assert users.status_code == 200
    assert {u["email"] for u in users.json()["users"]} == {ADMIN_EMAIL, "user@example.com"}
    assert _call("GET", "/api/admin/users?period=1y", ids["admin"]).status_code == 400

    assert _call("GET", "/api/admin/attention", ids["admin"]).status_code == 200
    assert _call("GET", "/api/admin/revenue", ids["admin"]).json()["revenue"]["fee_rate"] == 3.5
    assert _call("GET", "/api/admin/turns?status=problem", ids["admin"]).json()["total"] == 0
    assert _call("GET", "/api/admin/turns?date_from=12-01", ids["admin"]).status_code == 400
    assert _call("GET", "/api/admin/payments?status=bogus", ids["admin"]).status_code == 400
    assert _call("GET", "/api/admin/payments/NOPE", ids["admin"]).status_code == 404


# Qdrant 를 재시작하거나 모델이 모두 꺼져도 로그인·결제 리턴·웹훅은 받아야 한다.
# readiness 가 그것까지 묶으면 Service 에서 파드가 빠져 사이트 전체가 내려간다.
def test_ready_depends_only_on_the_database(ids, monkeypatch):
    def must_not_be_called():
        raise AssertionError("/ready must not check Qdrant or models")

    monkeypatch.setattr(server, "get_health_status", must_not_be_called)

    ok = _call("GET", "/ready", ids["user"])
    assert ok.status_code == 200
    assert ok.json() == {"status": "ready", "database": True}

    monkeypatch.setattr(server, "check_db_health", lambda: False)
    down = _call("GET", "/ready", ids["user"])
    assert down.status_code == 503
    assert down.json()["status"] == "not_ready"


# 부분 실패 턴은 기록에 남지만, 끝에 붙은 오류·중단 안내는 이전 답변의 일부가 아니다.
def test_history_drops_status_notices_from_assistant_text():
    partial = "부분 답변입니다.\n\n---\n*Gemini 서버가 일시적으로 과부하 상태입니다. 잠시 후 다시 시도해주세요.*"
    truncated = "긴 답변\n\n---\n*답변이 길이 제한에 걸려 여기서 끊겼습니다.*\n\n---\n*오류*"

    assert server._without_status_notices(partial) == "부분 답변입니다."
    assert server._without_status_notices(truncated) == "긴 답변"
    assert server._without_status_notices("표 아래 *강조*") == "표 아래 *강조*"
