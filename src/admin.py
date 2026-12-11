"""관리자 화면 전용 집계와 조작.

auth.py 는 서비스가 매 요청 쓰는 잔액·세션 로직을 갖고, 여기는 관리자만 부르는
집계와 무료 이용권 지급을 갖는다. 모델 단가는 chat.py 에 있으므로 비용은
호출하는 쪽이 넘겨주는 함수로 계산한다 — 이 모듈이 모델 클라이언트를 끌어오지
않게 하기 위해서다.
"""

from __future__ import annotations

import uuid

from src import auth

GRANT_MAX_AMOUNT = 10000
GRANT_REASON_MAX = 100


# ---------------------------------------------------------------------------
# 무료 이용권 지급 · 회수
# ---------------------------------------------------------------------------
def _check_grant(amount: int, reason: str) -> tuple[int, str]:
    amount = int(amount)
    reason = (reason or "").strip()
    if not 1 <= amount <= GRANT_MAX_AMOUNT:
        raise ValueError("amount")
    if not reason or len(reason) > GRANT_REASON_MAX:
        raise ValueError("reason")
    return amount, reason


def _insert_grant(conn, user_id: int, amount: int, reason: str, bulk_id: str | None) -> int:
    # 총 잔액만 올린다. paid_credits 는 그대로이므로 늘어난 몫은 무료분이다.
    conn.execute(
        "UPDATE users SET credits = credits + ?, updated_at = datetime('now') WHERE id = ?",
        (amount, user_id),
    )
    grant_id = conn.execute(
        "INSERT INTO credit_grants (user_id, amount, reason, bulk_id) VALUES (?, ?, ?, ?)",
        (user_id, amount, reason, bulk_id),
    ).lastrowid
    conn.execute(
        "INSERT INTO token_transactions (user_id, amount, type, memo) VALUES (?, ?, ?, ?)",
        (user_id, amount, "admin_grant", f"관리자 지급 · {reason}"),
    )
    return int(grant_id)


def grant_free_credits(user_id: int, amount: int, reason: str) -> dict | None:
    """한 사용자에게 무료 이용권을 더한다. 사용자가 없으면 None."""
    amount, reason = _check_grant(amount, reason)
    conn = auth._get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id FROM users WHERE id = ? AND deleted_at IS NULL", (user_id,)
        ).fetchone()
        if row is None:
            conn.rollback()
            return None
        grant_id = _insert_grant(conn, user_id, amount, reason, None)
        balance = conn.execute(
            "SELECT credits, paid_credits FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        conn.commit()
        return {
            "grant_id": grant_id,
            "credits": int(balance["credits"]),
            "paid_credits": int(balance["paid_credits"]),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def grant_free_credits_to_all(amount: int, reason: str) -> dict:
    """탈퇴하지 않은 모든 사용자에게 같은 수만큼 무료 이용권을 더한다."""
    amount, reason = _check_grant(amount, reason)
    bulk_id = uuid.uuid4().hex
    conn = auth._get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT id FROM users WHERE deleted_at IS NULL ORDER BY id"
        ).fetchall()
        for row in rows:
            _insert_grant(conn, int(row["id"]), amount, reason, bulk_id)
        conn.commit()
        return {
            "affected_users": len(rows),
            "total_credits": amount * len(rows),
            "bulk_id": bulk_id,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_credit_grants(user_id: int) -> list[dict]:
    conn = auth._get_conn()
    rows = conn.execute(
        """SELECT id, amount, reason, bulk_id, revoked_amount, revoked_at, created_at
             FROM credit_grants
            WHERE user_id = ?
            ORDER BY id DESC""",
        (user_id,),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def revoke_credit_grant(grant_id: int) -> dict:
    """지급 한 건을 거둔다. 현재 무료 잔액을 넘겨서는 절대 가져가지 않는다.

    구매분까지 건드리면 결제한 이용권을 관리자가 빼앗는 셈이 된다. 이미 써버린
    몫은 되돌릴 수 없으므로 남은 무료분만큼만 회수하고, 실제 회수량을 남긴다.
    """
    conn = auth._get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        grant = conn.execute(
            "SELECT * FROM credit_grants WHERE id = ?", (grant_id,)
        ).fetchone()
        if grant is None:
            conn.rollback()
            return {"ok": False, "code": "not_found"}
        if grant["revoked_at"] is not None:
            conn.rollback()
            return {"ok": False, "code": "already_revoked"}
        user = conn.execute(
            "SELECT credits, paid_credits FROM users WHERE id = ?", (grant["user_id"],)
        ).fetchone()
        free = max(0, int(user["credits"]) - int(user["paid_credits"])) if user else 0
        take = min(int(grant["amount"]), free)
        if take <= 0:
            conn.rollback()
            return {"ok": False, "code": "no_free_balance"}
        conn.execute(
            "UPDATE users SET credits = credits - ?, updated_at = datetime('now') WHERE id = ?",
            (take, grant["user_id"]),
        )
        conn.execute(
            """UPDATE credit_grants
                  SET revoked_amount = ?, revoked_at = datetime('now')
                WHERE id = ?""",
            (take, grant_id),
        )
        conn.execute(
            "INSERT INTO token_transactions (user_id, amount, type, memo) VALUES (?, ?, ?, ?)",
            (grant["user_id"], -take, "admin_revoke", f"관리자 지급 회수 · {grant['reason']}"),
        )
        balance = conn.execute(
            "SELECT credits, paid_credits FROM users WHERE id = ?", (grant["user_id"],)
        ).fetchone()
        conn.commit()
        return {
            "ok": True,
            "user_id": int(grant["user_id"]),
            "revoked": take,
            "granted": int(grant["amount"]),
            "credits": int(balance["credits"]),
            "paid_credits": int(balance["paid_credits"]),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
