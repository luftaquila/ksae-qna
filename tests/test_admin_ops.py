"""관리자 집계·지급 회귀 테스트.

무료 지급과 회수가 구매분을 건드리지 않는지, 환불 판정이 환불규정과 같은지,
매출·비용 계산과 "확인할 것" 목록이 기준대로 나오는지를 본다.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from src import admin, auth

NOW = datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc)  # 2026-12-11 12:00 KST


def _sql(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "DB_PATH", str(tmp_path / "admin-ops.db"))
    auth.init_db()
    auth.init_site_settings()
    yield


def _add_user(name: str = "u", credits: int = 0, paid: int = 0, deleted: bool = False) -> int:
    conn = auth._get_conn()
    user_id = conn.execute(
        """INSERT INTO users (google_id, email, name, credits, paid_credits, deleted_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (f"g-{name}", f"{name}@example.com", name, credits, paid, "2026-12-01 00:00:00" if deleted else None),
    ).lastrowid
    conn.commit()
    conn.close()
    return user_id


def _balance(user_id: int) -> tuple[int, int]:
    conn = auth._get_conn()
    row = conn.execute("SELECT credits, paid_credits FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    return int(row["credits"]), int(row["paid_credits"])


def _add_order(
    user_id: int | None,
    order_id: str,
    amount: int,
    *,
    status: str = "paid",
    quantity: int = 10,
    approved_at: datetime | None = None,
    cancelled_at: datetime | None = None,
    granted: int | None = None,
    lot_remaining: int | None = None,
    lot_expires_at: datetime | None = None,
) -> None:
    conn = auth._get_conn()
    conn.execute(
        """INSERT INTO payments (order_id, user_id, user_email, quantity, unit_price, amount,
                                 goods_name, status, tid, granted, approved_at, cancelled_at)
           VALUES (?, ?, ?, ?, ?, ?, 'PitBot 이용권', ?, 'tid-1', ?, ?, ?)""",
        (
            order_id,
            user_id,
            "buyer@example.com",
            quantity,
            amount // quantity,
            amount,
            status,
            quantity if granted is None else granted,
            _sql(approved_at) if approved_at else None,
            _sql(cancelled_at) if cancelled_at else None,
        ),
    )
    if lot_remaining is not None and user_id is not None:
        conn.execute(
            """INSERT INTO credit_lots (user_id, order_id, quantity, remaining, expires_at)
               VALUES (?, ?, ?, ?, ?)""",
            (user_id, order_id, quantity, lot_remaining, _sql(lot_expires_at or NOW + timedelta(days=80))),
        )
    conn.commit()
    conn.close()


def _transactions(user_id: int) -> list[tuple[int, str, str]]:
    conn = auth._get_conn()
    rows = conn.execute(
        "SELECT amount, type, memo FROM token_transactions WHERE user_id = ? ORDER BY id", (user_id,)
    ).fetchall()
    conn.close()
    return [(int(r["amount"]), r["type"], r["memo"]) for r in rows]


# ---------------------------------------------------------------------------
# 지급 · 회수
# ---------------------------------------------------------------------------
def test_a_grant_adds_free_credits_and_records_the_reason(db):
    user_id = _add_user(credits=12, paid=10)

    result = admin.grant_free_credits(user_id, 5, "  장애 보상  ")

    assert _balance(user_id) == (17, 10)
    assert result["credits"] == 17
    assert _transactions(user_id) == [(5, "admin_grant", "관리자 지급 · 장애 보상")]
    grants = admin.list_credit_grants(user_id)
    assert [(g["amount"], g["reason"], g["revoked_at"]) for g in grants] == [(5, "장애 보상", None)]


@pytest.mark.parametrize("amount, reason", [(0, "사유"), (10001, "사유"), (3, ""), (3, "   "), (3, "가" * 101)])
def test_a_grant_needs_a_reason_and_a_sane_amount(db, amount, reason):
    user_id = _add_user(credits=1)
    with pytest.raises(ValueError):
        admin.grant_free_credits(user_id, amount, reason)
    assert _balance(user_id) == (1, 0)
    assert _transactions(user_id) == []


def test_a_withdrawn_or_missing_user_gets_nothing(db):
    gone = _add_user("gone", deleted=True)
    assert admin.grant_free_credits(gone, 5, "보상") is None
    assert admin.grant_free_credits(9999, 5, "보상") is None
    assert _balance(gone) == (0, 0)


def test_revoke_takes_back_the_whole_grant_while_it_is_unspent(db):
    user_id = _add_user(credits=3)
    grant = admin.grant_free_credits(user_id, 5, "이벤트")

    result = admin.revoke_credit_grant(grant["grant_id"])

    assert result["ok"] and result["revoked"] == 5
    assert _balance(user_id) == (3, 0)
    assert _transactions(user_id)[-1] == (-5, "admin_revoke", "관리자 지급 회수 · 이벤트")
    assert admin.list_credit_grants(user_id)[0]["revoked_amount"] == 5


def test_revoke_never_reaches_into_purchased_credits(db):
    # 무료 2장 + 구매 10장. 5장을 지급한 뒤 6장을 쓰면 무료분은 1장만 남는다.
    user_id = _add_user(credits=12, paid=10)
    _add_order(user_id, "ORDER-1", 1000, approved_at=NOW, lot_remaining=10)
    grant = admin.grant_free_credits(user_id, 5, "보상")
    assert auth.deduct_credit(user_id, 6)
    assert _balance(user_id) == (11, 10)

    result = admin.revoke_credit_grant(grant["grant_id"])

    assert result["revoked"] == 1
    assert _balance(user_id) == (10, 10)


def test_revoke_refuses_when_no_free_balance_is_left_or_it_was_already_revoked(db):
    user_id = _add_user(credits=10, paid=10)
    grant = admin.grant_free_credits(user_id, 2, "보상")
    assert auth.deduct_credit(user_id, 2)

    assert admin.revoke_credit_grant(grant["grant_id"]) == {"ok": False, "code": "no_free_balance"}
    assert _balance(user_id) == (10, 10)

    other = admin.grant_free_credits(user_id, 3, "보상 2")
    assert admin.revoke_credit_grant(other["grant_id"])["ok"]
    assert admin.revoke_credit_grant(other["grant_id"]) == {"ok": False, "code": "already_revoked"}
    assert admin.revoke_credit_grant(424242) == {"ok": False, "code": "not_found"}


def test_grant_to_all_skips_withdrawn_accounts_and_shares_one_batch(db):
    a = _add_user("a", credits=1)
    b = _add_user("b", credits=7, paid=5)
    gone = _add_user("gone", deleted=True)

    result = admin.grant_free_credits_to_all(4, "점검 보상")

    assert result["affected_users"] == 2 and result["total_credits"] == 8
    assert _balance(a) == (5, 0)
    assert _balance(b) == (11, 5)
    assert _balance(gone) == (0, 0)
    bulk_ids = {admin.list_credit_grants(uid)[0]["bulk_id"] for uid in (a, b)}
    assert bulk_ids == {result["bulk_id"]}


# ---------------------------------------------------------------------------
# 환불 판정
# ---------------------------------------------------------------------------
def test_refund_is_eligible_within_seven_days_with_the_lot_untouched(db):
    user_id = _add_user(credits=10, paid=10)
    _add_order(user_id, "FRESH", 1000, approved_at=NOW - timedelta(days=6), lot_remaining=10)

    verdict = admin.refund_eligibility(admin.get_order_with_lot("FRESH"), NOW)

    assert verdict["eligible"] is True
    assert verdict["deadline"] == _sql(NOW + timedelta(days=1))


def test_refund_is_refused_after_seven_days(db):
    user_id = _add_user(credits=10, paid=10)
    _add_order(user_id, "OLD", 1000, approved_at=NOW - timedelta(days=7, minutes=1), lot_remaining=10)

    verdict = admin.refund_eligibility(admin.get_order_with_lot("OLD"), NOW)

    assert (verdict["eligible"], verdict["code"]) == (False, "window_passed")


def test_refund_is_refused_once_a_single_credit_of_the_order_is_used(db):
    user_id = _add_user(credits=9, paid=9)
    _add_order(user_id, "USED", 1000, approved_at=NOW - timedelta(days=1), lot_remaining=9)

    verdict = admin.refund_eligibility(admin.get_order_with_lot("USED"), NOW)

    assert (verdict["eligible"], verdict["code"]) == (False, "used")


def test_an_order_that_granted_nothing_is_refundable_and_others_are_not_paid(db):
    _add_order(None, "ORPHAN", 1000, approved_at=NOW - timedelta(days=1), granted=0)
    _add_order(None, "GONE", 1000, status="cancelled", approved_at=NOW - timedelta(days=1))

    assert admin.refund_eligibility(admin.get_order_with_lot("ORPHAN"), NOW)["eligible"] is True
    assert admin.refund_eligibility(admin.get_order_with_lot("GONE"), NOW)["code"] == "not_paid"


def test_reclaimable_credits_follow_the_cancel_rule(db):
    # 구매 10장 중 4장을 이미 썼으면 취소 때 회수되는 것은 남은 구매분 6장이다.
    user_id = _add_user(credits=8, paid=6)
    _add_order(user_id, "PART", 1000, approved_at=NOW, lot_remaining=6)
    _add_order(None, "NOBODY", 1000, approved_at=NOW, granted=0)

    assert admin.reclaimable_credits(admin.get_order_with_lot("PART")) == 6
    assert admin.reclaimable_credits(admin.get_order_with_lot("NOBODY")) == 0


def test_order_search_matches_email_or_order_number_and_filters_status(db):
    user_id = _add_user(credits=10, paid=10)
    _add_order(user_id, "ORDER-AAA", 1000, approved_at=NOW)
    _add_order(user_id, "ORDER-BBB", 2000, status="cancelled", approved_at=NOW, cancelled_at=NOW)
    _add_order(None, "ORDER-CCC", 3000, approved_at=NOW, granted=0)

    assert [o["order_id"] for o in admin.search_orders("bbb")] == ["ORDER-BBB"]
    assert len(admin.search_orders("buyer@")) == 3
    assert [o["order_id"] for o in admin.search_orders("", "cancelled")] == ["ORDER-BBB"]
    assert [o["order_id"] for o in admin.search_orders("", "ungranted")] == ["ORDER-CCC"]
    assert admin.search_orders("%") == []
    with pytest.raises(ValueError):
        admin.search_orders("", "bogus")


# ---------------------------------------------------------------------------
# 매출과 비용
# ---------------------------------------------------------------------------
def _cost(model, input_tokens, output_tokens, thinking_tokens):
    rate = {"cheap": 1.0}.get(model, 2.0)
    return (input_tokens + output_tokens + thinking_tokens) * rate / 1_000_000


def _add_answer(user_id: int, model: str | None, tokens: int, created_at: datetime) -> None:
    conn = auth._get_conn()
    session_id = conn.execute("INSERT INTO sessions (user_id) VALUES (?)", (user_id,)).lastrowid
    conn.execute(
        """INSERT INTO messages (session_id, role, content, model, input_tokens, output_tokens,
                                 thinking_tokens, created_at)
           VALUES (?, 'assistant', 'a', ?, ?, 0, 0, ?)""",
        (session_id, model, tokens, _sql(created_at)),
    )
    conn.commit()
    conn.close()


def test_revenue_splits_this_month_from_the_total_and_estimates_fee(db):
    auth.set_site_setting("payment_fee_rate", "3.5")
    user_id = _add_user(credits=30, paid=30)
    # 지난달 결제 10,000원은 누적에만 잡힌다.
    _add_order(user_id, "NOV", 10000, approved_at=datetime(2026, 11, 20, tzinfo=timezone.utc))
    # 이번 달 결제 20,000원 중 5,000원 주문이 이번 달에 취소됐다.
    _add_order(user_id, "DEC-1", 15000, approved_at=datetime(2026, 12, 2, tzinfo=timezone.utc))
    _add_order(
        user_id,
        "DEC-2",
        5000,
        status="cancelled",
        approved_at=datetime(2026, 12, 3, tzinfo=timezone.utc),
        cancelled_at=datetime(2026, 12, 4, tzinfo=timezone.utc),
    )
    # 11월 30일 15:30 UTC 는 KST 로 12월 1일이다 — 달의 경계는 KST 로 자른다.
    _add_order(user_id, "KST-EDGE", 1000, approved_at=datetime(2026, 11, 30, 15, 30, tzinfo=timezone.utc))
    _add_answer(user_id, "cheap", 1_000_000, datetime(2026, 12, 5, tzinfo=timezone.utc))
    _add_answer(user_id, None, 1_000_000, datetime(2026, 11, 5, tzinfo=timezone.utc))

    stats = admin.get_revenue_stats(_cost, now=NOW)

    month = stats["month"]
    assert (month["paid_krw"], month["cancelled_krw"]) == (21000, 5000)
    assert month["fee_krw"] == round(16000 * 0.035)
    assert month["net_krw"] == 16000 - month["fee_krw"]
    assert month["cost_usd"] == pytest.approx(1.0)
    total = stats["total"]
    assert (total["paid_krw"], total["cancelled_krw"]) == (31000, 5000)
    assert total["cost_usd"] == pytest.approx(3.0)
    assert stats["usd_krw_rate"] is None
    days = {day["date"]: day for day in stats["daily"]}
    assert len(stats["daily"]) == 30
    assert days["2026-12-04"]["cancelled_krw"] == 5000
    assert days["2026-12-01"]["paid_krw"] == 1000
    assert days["2026-12-05"]["cost_usd"] == pytest.approx(1.0)


def test_revenue_counts_outstanding_and_expiring_purchased_credits(db):
    live = _add_user("live", credits=33, paid=30)
    gone = _add_user("gone", deleted=True)
    _add_order(live, "SOON", 1000, approved_at=NOW, lot_remaining=10, lot_expires_at=NOW + timedelta(days=5))
    _add_order(live, "MID", 1000, approved_at=NOW, lot_remaining=10, lot_expires_at=NOW + timedelta(days=20))
    _add_order(live, "LATE", 1000, approved_at=NOW, lot_remaining=10, lot_expires_at=NOW + timedelta(days=80))
    _add_order(live, "DEAD", 1000, approved_at=NOW, lot_remaining=10, lot_expires_at=NOW - timedelta(days=1))
    _add_order(gone, "GONE", 1000, approved_at=NOW, lot_remaining=10)

    credits = admin.get_revenue_stats(_cost, now=NOW)["credits"]

    assert credits == {
        "outstanding_paid": 30,
        "expiring_7d": 10,
        "expiring_30d": 20,
        "outstanding_free": 3,
    }


def test_an_unset_or_invalid_exchange_rate_reads_as_missing(db):
    assert admin.get_usd_krw_rate() is None
    auth.set_site_setting("usd_krw_rate", "abc")
    assert admin.get_usd_krw_rate() is None
    auth.set_site_setting("usd_krw_rate", "1400")
    assert admin.get_usd_krw_rate() == 1400.0
    auth.set_site_setting("payment_fee_rate", "")
    assert admin.get_payment_fee_rate() == 3.5


# ---------------------------------------------------------------------------
# 확인할 것
# ---------------------------------------------------------------------------
_HEALTHY_MODELS = [{"id": "a", "label": "A", "available": True}, {"id": "b", "label": "B", "available": True}]


def _attention(**overrides):
    options = {
        "unlimited": False,
        "models": _HEALTHY_MODELS,
        "payments_configured": True,
        "qdrant_ok": True,
        "now": NOW,
    }
    options.update(overrides)
    return admin.get_attention_items(**options)


def _mark_refill_done(period: str = "2026-12") -> None:
    conn = auth._get_conn()
    conn.execute(
        "INSERT INTO monthly_credit_refills (period, target_credits, affected_users, total_credits) VALUES (?, 20, 0, 0)",
        (period,),
    )
    conn.commit()
    conn.close()


def _add_turn(turn_id: str, status: str, created_at: datetime, **fields) -> None:
    conn = auth._get_conn()
    user_id = fields.pop("user_id", None) or _add_user(f"turn-{turn_id}")
    session_id = conn.execute(
        "INSERT INTO sessions (user_id, title) VALUES (?, ?)", (user_id, fields.pop("title", "대화"))
    ).lastrowid
    columns = {
        "id": turn_id,
        "session_id": session_id,
        "query": "질문",
        "requested_model": "a",
        "status": status,
        "created_at": _sql(created_at),
        **fields,
    }
    conn.execute(
        f"INSERT INTO chat_turns ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
        tuple(columns.values()),
    )
    conn.commit()
    conn.close()


def test_a_clean_service_has_nothing_to_check(db):
    _mark_refill_done()
    assert _attention() == []


def test_every_attention_condition_is_reported_errors_first(db):
    _add_turn("t-failed", "error", NOW - timedelta(hours=2))
    _add_turn("t-partial", "partial_error", NOW - timedelta(hours=3))
    _add_turn("t-old-failed", "error", NOW - timedelta(hours=30))
    _add_turn("t-stuck", "pending", NOW - timedelta(minutes=20))
    _add_turn("t-running", "pending", NOW - timedelta(minutes=5))
    _add_order(None, "ORPHAN", 1000, approved_at=NOW, granted=0)

    items = _attention(
        unlimited=True,
        models=[{"id": "a", "label": "A", "available": True}, {"id": "b", "label": "B", "available": False}],
        payments_configured=False,
        qdrant_ok=False,
    )

    by_key = {item["key"]: item for item in items}
    assert set(by_key) == {
        "ungranted_orders",
        "qdrant_down",
        "models_off",
        "failed_turns",
        "stuck_turns",
        "unlimited",
        "payments_unconfigured",
        "refill_missing",
    }
    assert by_key["failed_turns"]["count"] == 2
    assert by_key["stuck_turns"]["count"] == 1
    assert by_key["ungranted_orders"]["count"] == 1
    assert "B" in by_key["models_off"]["text"]
    levels = [item["level"] for item in items]
    assert levels == sorted(levels, key=lambda level: 0 if level == "error" else 1)


def test_all_models_off_is_an_error(db):
    _mark_refill_done()
    items = _attention(models=[{"id": "a", "label": "A", "available": False}])
    assert [(i["key"], i["level"]) for i in items] == [("models_all_off", "error")]


def test_refill_check_waits_for_the_second_day_and_accepts_a_manual_refill(db):
    first_day = datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc)  # 12월 1일 08:00 KST
    assert all(i["key"] != "refill_missing" for i in _attention(now=first_day))
    assert any(i["key"] == "refill_missing" for i in _attention())

    auth.set_site_setting("manual_refill_period", "2026-12")
    assert all(i["key"] != "refill_missing" for i in _attention())

    auth.set_site_setting("manual_refill_period", "")
    auth.set_site_setting("monthly_refill_credits", "0")
    assert all(i["key"] != "refill_missing" for i in _attention())


def test_admin_refill_marks_the_month_as_handled(db):
    auth.admin_refill_credits_to_floor(20)
    period = datetime.now(auth.KST).strftime("%Y-%m")
    assert auth.get_site_setting("manual_refill_period") == period


# ---------------------------------------------------------------------------
# 질문 처리 기록
# ---------------------------------------------------------------------------
def test_turn_log_filters_and_joins_user_and_conversation(db):
    user_id = _add_user("pit")
    _add_turn(
        "fallback",
        "success_fallback",
        NOW - timedelta(hours=1),
        user_id=user_id,
        title="지상고",
        attempted_models=json.dumps(["a", "b"]),
        retrieval_status="ok",
        credit_refunded=0,
    )
    _add_turn("error", "error", NOW - timedelta(days=2), user_id=user_id, retrieval_status="failed", credit_refunded=1)
    _add_turn("fine", "success", NOW - timedelta(hours=1), user_id=user_id, retrieval_status="ok")

    problems = admin.list_turn_log(status="problem")
    assert problems["total"] == 2
    first = problems["turns"][0]
    assert (first["id"], first["user_name"], first["session_title"]) == ("fallback", "pit", "지상고")
    assert first["attempted_models"] == ["a", "b"]

    assert [t["id"] for t in admin.list_turn_log(status="problem", retrieval="degraded")["turns"]] == ["error"]
    assert [t["id"] for t in admin.list_turn_log(status="failed")["turns"]] == ["error"]
    assert admin.list_turn_log(status="error")["turns"][0]["credit_refunded"] == 1

    today = NOW.astimezone(auth.KST).date().isoformat()
    dated = admin.list_turn_log(status="problem", date_from=today, date_to=today)
    assert [t["id"] for t in dated["turns"]] == ["fallback"]

    for bad in ({"status": "nope"}, {"retrieval": "nope"}, {"date_from": "2026/12/01"}):
        with pytest.raises(ValueError):
            admin.list_turn_log(**bad)


def test_a_completed_turn_records_whether_the_credit_came_back(db, monkeypatch):
    user_id = _add_user(credits=1)
    _add_turn("t1", "pending", NOW, user_id=user_id)
    auth.complete_chat_turn(
        "t1",
        assistant_message_id=None,
        resolved_model=None,
        resolved_model_id=None,
        attempted_models=None,
        rewritten_query=None,
        competition=None,
        source_ids=None,
        retrieval_status="ok",
        status="error",
        error_provider="gemini",
        error_code="rate_limit",
        error_message="quota",
        finish_reason=None,
        input_tokens=None,
        output_tokens=None,
        thinking_tokens=None,
        retrieval_ms=None,
        rerank_ms=None,
        first_token_ms=None,
        generation_ms=None,
        total_ms=None,
        credit_refunded=True,
    )
    assert admin.list_turn_log(status="error")["turns"][0]["credit_refunded"] == 1

    assert auth.refund_credit(user_id) is True
    auth.set_site_setting("unlimited_credits", "true")
    assert auth.refund_credit(user_id) is False


# ---------------------------------------------------------------------------
# 사용자별
# ---------------------------------------------------------------------------
def test_user_list_separates_period_usage_from_balances(db):
    buyer = _add_user("buyer", credits=25, paid=20)
    idle = _add_user("idle", credits=3)
    _add_user("gone", deleted=True)
    _add_order(buyer, "B-1", 2000, approved_at=NOW - timedelta(days=40), lot_remaining=20,
               lot_expires_at=NOW + timedelta(days=50))
    _add_order(buyer, "B-2", 1000, status="cancelled", approved_at=NOW, cancelled_at=NOW)
    _add_answer(buyer, "cheap", 100, NOW - timedelta(days=1))
    _add_answer(buyer, "cheap", 50, NOW - timedelta(days=60))
    _add_turn("recent-error", "error", NOW - timedelta(days=1), user_id=buyer)
    _add_turn("old-error", "error", NOW - timedelta(days=60), user_id=buyer)
    conn = auth._get_conn()
    session_id = conn.execute("INSERT INTO sessions (user_id) VALUES (?)", (buyer,)).lastrowid
    conn.execute(
        "INSERT INTO messages (session_id, role, content, created_at) VALUES (?, 'user', 'q', ?)",
        (session_id, _sql(NOW - timedelta(days=2))),
    )
    conn.commit()
    conn.close()

    users = {u["name"]: u for u in admin.list_users_for_admin(30, now=NOW)}

    assert set(users) == {"buyer", "idle"}
    b = users["buyer"]
    assert (b["credits"], b["paid_credits"], b["free_credits"]) == (25, 20, 5)
    assert (b["questions"], b["errors"], b["input_tokens"]) == (1, 1, 100)
    assert (b["paid_krw"], b["orders"]) == (2000, 1)
    assert b["next_expiry"] == _sql(NOW + timedelta(days=50))
    assert users["idle"]["questions"] == 0 and users["idle"]["paid_krw"] == 0

    lifetime = {u["name"]: u for u in admin.list_users_for_admin(None, now=NOW)}
    assert (lifetime["buyer"]["errors"], lifetime["buyer"]["input_tokens"]) == (2, 150)


def test_user_detail_lists_live_lots_and_grants(db):
    user_id = _add_user(credits=12, paid=10)
    _add_order(user_id, "LOT", 1000, approved_at=NOW, lot_remaining=10)
    admin.grant_free_credits(user_id, 2, "보상")

    detail = admin.get_user_admin_detail(user_id)

    assert detail["user"]["free_credits"] == 4
    assert [(lot["order_id"], lot["remaining"]) for lot in detail["lots"]] == [("LOT", 10)]
    assert [g["reason"] for g in detail["grants"]] == ["보상"]
    assert detail["transactions"][0]["type"] == "admin_grant"
    assert admin.get_user_admin_detail(424242) is None


def test_overview_new_users_ignores_withdrawn_accounts(db):
    _add_user("stay")
    _add_user("gone", deleted=True)
    stats = auth.get_admin_overview_stats(30)
    assert stats["users"]["new_users"] == stats["users"]["total_users"] == 1


# ---------------------------------------------------------------------------
# 검색 데이터
# ---------------------------------------------------------------------------
def test_crawl_meta_is_read_when_present(tmp_path):
    assert admin.read_crawl_meta(tmp_path / "missing.json") is None

    good = tmp_path / "crawl_meta.json"
    good.write_text(json.dumps({"crawled_at": "2026-12-10T01:02:03+00:00", "total_count": 40, "failed_count": 2}))
    assert admin.read_crawl_meta(good) == {
        "crawled_at": "2026-12-10T01:02:03+00:00",
        "failed_count": 2,
        "total_count": 40,
    }

    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert admin.read_crawl_meta(bad) == {"invalid": True}
