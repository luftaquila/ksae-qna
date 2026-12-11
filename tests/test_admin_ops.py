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


def test_overview_new_users_ignores_withdrawn_accounts(db):
    _add_user("stay")
    _add_user("gone", deleted=True)
    stats = auth.get_admin_overview_stats(30)
    assert stats["users"]["new_users"] == stats["users"]["total_users"] == 1
