"""관리자 화면 전용 집계와 조작.

auth.py 는 서비스가 매 요청 쓰는 잔액·세션 로직을 갖고, 여기는 관리자만 부르는
집계와 무료 이용권 지급을 갖는다. 모델 단가는 chat.py 에 있으므로 비용은
호출하는 쪽이 넘겨주는 함수로 계산한다 — 이 모듈이 모델 클라이언트를 끌어오지
않게 하기 위해서다.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src import auth
from src.auth import KST

# (model, input_tokens, output_tokens, thinking_tokens) -> USD
CostFn = Callable[[str | None, int, int, int], float]

GRANT_MAX_AMOUNT = 10000
GRANT_REASON_MAX = 100
REFUND_WINDOW_DAYS = 7
PAYMENT_STATUSES = ("pending", "paid", "failed", "cancelled", "expired")
TURN_PROBLEM_STATUSES = ("error", "partial_error", "success_fallback")
TURN_STATUSES = ("pending", "success", *TURN_PROBLEM_STATUSES)
TURN_FAILED_STATUSES = ("error", "partial_error")
RETRIEVAL_FILTERS = {
    "degraded": ("partial", "failed"),
    "partial": ("partial",),
    "failed": ("failed",),
    "ok": ("ok",),
}
CRAWL_META_PATH = Path("data/raw/crawl_meta.json")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _sql_time(moment: datetime) -> str:
    """SQLite datetime('now') 와 같은 UTC 문자열."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse_sql_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now


def _kst_day_start(day: str) -> datetime:
    """'YYYY-MM-DD' (KST) 의 0시. 형식이 틀리면 ValueError."""
    if not _DATE_RE.match(day or ""):
        raise ValueError("invalid date")
    return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=KST)


def _period_since(days: int | None, now: datetime) -> str | None:
    if days is None:
        return None
    if days not in (7, 30):
        raise ValueError("days must be 7, 30, or None")
    return _sql_time(now - timedelta(days=days))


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


# ---------------------------------------------------------------------------
# 결제
# ---------------------------------------------------------------------------
def refund_eligibility(order: dict, now: datetime | None = None) -> dict:
    """환불규정(결제 후 7일 이내, 그 주문의 이용권을 한 장도 쓰지 않음) 판정.

    order 에는 payments 행과 그 주문 lot 의 quantity/remaining 이 실려 있어야 한다.
    """
    now = _now(now)
    approved = _parse_sql_time(order.get("approved_at"))
    if order.get("status") != "paid" or approved is None:
        return {"eligible": False, "code": "not_paid", "deadline": None}
    deadline = approved + timedelta(days=REFUND_WINDOW_DAYS)
    result = {"deadline": _sql_time(deadline)}
    if now > deadline:
        return {**result, "eligible": False, "code": "window_passed"}
    granted = int(order.get("granted") or 0)
    if granted > 0:
        quantity = order.get("lot_quantity")
        remaining = order.get("lot_remaining")
        lot_expires = _parse_sql_time(order.get("lot_expires_at"))
        if (
            quantity is None
            or remaining is None
            or int(remaining) < int(quantity)
            or (lot_expires is not None and lot_expires <= now)
        ):
            return {**result, "eligible": False, "code": "used"}
    return {**result, "eligible": True, "code": "eligible"}


_ORDER_SELECT = """
    SELECT p.*,
           (SELECT quantity FROM credit_lots WHERE order_id = p.order_id ORDER BY id LIMIT 1) AS lot_quantity,
           (SELECT remaining FROM credit_lots WHERE order_id = p.order_id ORDER BY id LIMIT 1) AS lot_remaining,
           (SELECT expires_at FROM credit_lots WHERE order_id = p.order_id ORDER BY id LIMIT 1) AS lot_expires_at,
           (SELECT paid_credits FROM users WHERE id = p.user_id) AS user_paid_credits
      FROM payments p
"""


def reclaimable_credits(order: dict) -> int:
    """취소하면 회수될 장수. payments.reclaim_order 와 같은 계산이다."""
    if order.get("status") != "paid" or order.get("user_id") is None:
        return 0
    return max(0, min(int(order.get("granted") or 0), int(order.get("user_paid_credits") or 0)))


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_orders(query: str = "", status: str = "", limit: int = 200) -> list[dict]:
    """이메일·주문번호 부분 일치와 상태로 주문을 찾는다.

    status 'ungranted' 는 결제 완료인데 이용권이 나가지 않은 주문이다.
    """
    clauses: list[str] = []
    params: list = []
    query = (query or "").strip()
    if query:
        clauses.append("(p.user_email LIKE ? ESCAPE '\\' OR p.order_id LIKE ? ESCAPE '\\')")
        params.extend([_like(query), _like(query)])
    if status == "ungranted":
        clauses.append("p.status = 'paid' AND COALESCE(p.granted, 0) = 0")
    elif status:
        if status not in PAYMENT_STATUSES:
            raise ValueError("status")
        clauses.append("p.status = ?")
        params.append(status)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    limit = max(1, min(int(limit), 500))
    conn = auth._get_conn()
    rows = conn.execute(
        f"{_ORDER_SELECT}{where} ORDER BY p.id DESC LIMIT ?", (*params, limit)
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_order_with_lot(order_id: str) -> dict | None:
    conn = auth._get_conn()
    row = conn.execute(f"{_ORDER_SELECT} WHERE p.order_id = ?", (order_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# 오류 · 폴백 질문 기록
# ---------------------------------------------------------------------------
def list_turn_log(
    *,
    status: str = "",
    retrieval: str = "",
    date_from: str = "",
    date_to: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """chat_turns 를 사용자·대화와 묶어 돌려준다. 날짜는 KST 기준 YYYY-MM-DD.

    status 'problem' 은 오류·부분 오류·폴백, 'failed' 는 오류·부분 오류다.
    """
    clauses: list[str] = []
    params: list = []
    if status in ("problem", "failed"):
        values = TURN_PROBLEM_STATUSES if status == "problem" else TURN_FAILED_STATUSES
        clauses.append(f"ct.status IN ({','.join('?' * len(values))})")
        params.extend(values)
    elif status:
        if status not in TURN_STATUSES:
            raise ValueError("status")
        clauses.append("ct.status = ?")
        params.append(status)
    if retrieval:
        values = RETRIEVAL_FILTERS.get(retrieval)
        if values is None:
            raise ValueError("retrieval")
        clauses.append(f"ct.retrieval_status IN ({','.join('?' * len(values))})")
        params.extend(values)
    if date_from:
        clauses.append("ct.created_at >= ?")
        params.append(_sql_time(_kst_day_start(date_from)))
    if date_to:
        clauses.append("ct.created_at < ?")
        params.append(_sql_time(_kst_day_start(date_to) + timedelta(days=1)))
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))

    conn = auth._get_conn()
    total = conn.execute(
        f"""SELECT COUNT(*) AS count
              FROM chat_turns ct
              JOIN sessions s ON s.id = ct.session_id{where}""",
        params,
    ).fetchone()["count"]
    rows = conn.execute(
        f"""SELECT ct.*, s.user_id, s.title AS session_title,
                   s.deleted_at AS session_deleted_at,
                   u.name AS user_name, u.email AS user_email
              FROM chat_turns ct
              JOIN sessions s ON s.id = ct.session_id
              LEFT JOIN users u ON u.id = s.user_id{where}
             ORDER BY ct.created_at DESC, ct.id
             LIMIT ? OFFSET ?""",
        (*params, limit, offset),
    ).fetchall()
    conn.close()

    turns = []
    for row in rows:
        turn = dict(row)
        try:
            attempted = json.loads(turn.get("attempted_models") or "[]")
        except (TypeError, ValueError):
            attempted = []
        turn["attempted_models"] = attempted if isinstance(attempted, list) else []
        turns.append(turn)
    return {"turns": turns, "total": int(total)}


# ---------------------------------------------------------------------------
# 사용자별
# ---------------------------------------------------------------------------
def list_users_for_admin(days: int | None = 30, *, now: datetime | None = None) -> list[dict]:
    """탈퇴하지 않은 사용자와 기간 사용량.

    잔액·누적 결제는 현재값이고, 질문·오류·토큰은 기간 값이다.
    """
    now = _now(now)
    since = _period_since(days, now)
    period = "" if since is None else " AND {col} >= ?"
    period_params: tuple = () if since is None else (since,)
    now_sql = _sql_time(now)

    conn = auth._get_conn()
    users = [
        dict(row)
        for row in conn.execute(
            """SELECT id, name, email, picture, credits, paid_credits, created_at
                 FROM users
                WHERE deleted_at IS NULL
                ORDER BY created_at DESC, id DESC"""
        ).fetchall()
    ]
    last_active = {
        row["user_id"]: row["last_active_at"]
        for row in conn.execute(
            """SELECT s.user_id, MAX(m.created_at) AS last_active_at
                 FROM messages m JOIN sessions s ON s.id = m.session_id
                WHERE m.role = 'user'
                GROUP BY s.user_id"""
        ).fetchall()
    }
    questions = {
        row["user_id"]: int(row["count"])
        for row in conn.execute(
            f"""SELECT s.user_id, COUNT(*) AS count
                  FROM messages m JOIN sessions s ON s.id = m.session_id
                 WHERE m.role = 'user'{period.format(col='m.created_at')}
                 GROUP BY s.user_id""",
            period_params,
        ).fetchall()
    }
    errors = {
        row["user_id"]: int(row["count"])
        for row in conn.execute(
            f"""SELECT s.user_id, COUNT(*) AS count
                  FROM chat_turns ct JOIN sessions s ON s.id = ct.session_id
                 WHERE ct.status IN ('error', 'partial_error'){period.format(col='ct.created_at')}
                 GROUP BY s.user_id""",
            period_params,
        ).fetchall()
    }
    usage: dict[int, list[dict]] = {}
    for row in conn.execute(
        f"""SELECT s.user_id, m.model,
                   COALESCE(SUM(m.input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(m.output_tokens), 0) AS output_tokens,
                   COALESCE(SUM(m.thinking_tokens), 0) AS thinking_tokens,
                   COUNT(*) AS message_count
              FROM messages m JOIN sessions s ON s.id = m.session_id
             WHERE m.role = 'assistant'
               AND (m.input_tokens IS NOT NULL OR m.output_tokens IS NOT NULL OR m.thinking_tokens IS NOT NULL)
               {period.format(col='m.created_at')}
             GROUP BY s.user_id, m.model
             ORDER BY s.user_id, m.model""",
        period_params,
    ).fetchall():
        usage.setdefault(row["user_id"], []).append(
            {key: row[key] for key in ("model", "input_tokens", "output_tokens", "thinking_tokens", "message_count")}
        )
    paid = {
        row["user_id"]: (int(row["paid_krw"]), int(row["orders"]))
        for row in conn.execute(
            """SELECT user_id, COALESCE(SUM(amount), 0) AS paid_krw, COUNT(*) AS orders
                 FROM payments
                WHERE status = 'paid' AND user_id IS NOT NULL
                GROUP BY user_id"""
        ).fetchall()
    }
    next_expiry = {
        row["user_id"]: row["expires_at"]
        for row in conn.execute(
            """SELECT user_id, MIN(expires_at) AS expires_at
                 FROM credit_lots
                WHERE remaining > 0 AND expires_at > ?
                GROUP BY user_id""",
            (now_sql,),
        ).fetchall()
    }
    conn.close()

    for user in users:
        uid = user["id"]
        model_usage = usage.get(uid, [])
        user["free_credits"] = max(0, int(user["credits"]) - int(user["paid_credits"]))
        user["last_active_at"] = last_active.get(uid)
        user["questions"] = questions.get(uid, 0)
        user["errors"] = errors.get(uid, 0)
        user["model_usage"] = model_usage
        user["input_tokens"] = sum(int(u["input_tokens"]) for u in model_usage)
        user["output_tokens"] = sum(int(u["output_tokens"]) for u in model_usage)
        user["thinking_tokens"] = sum(int(u["thinking_tokens"]) for u in model_usage)
        user["paid_krw"], user["orders"] = paid.get(uid, (0, 0))
        user["next_expiry"] = next_expiry.get(uid)
    return users


def get_user_admin_detail(user_id: int, *, now: datetime | None = None) -> dict | None:
    """잔액 구성, 살아 있는 구매 묶음, 관리자 지급, 최근 이용 내역과 결제."""
    now_sql = _sql_time(_now(now))
    conn = auth._get_conn()
    user = conn.execute(
        """SELECT id, name, email, credits, paid_credits
             FROM users WHERE id = ? AND deleted_at IS NULL""",
        (user_id,),
    ).fetchone()
    if user is None:
        conn.close()
        return None
    lots = conn.execute(
        """SELECT order_id, quantity, remaining, expires_at, created_at
             FROM credit_lots
            WHERE user_id = ? AND remaining > 0 AND expires_at > ?
            ORDER BY expires_at, id""",
        (user_id, now_sql),
    ).fetchall()
    transactions = conn.execute(
        """SELECT amount, type, memo, created_at
             FROM token_transactions
            WHERE user_id = ?
            ORDER BY id DESC LIMIT 50""",
        (user_id,),
    ).fetchall()
    orders = conn.execute(
        """SELECT order_id, quantity, amount, status, approved_at, cancelled_at, created_at
             FROM payments
            WHERE user_id = ?
            ORDER BY id DESC LIMIT 20""",
        (user_id,),
    ).fetchall()
    conn.close()
    credits = int(user["credits"])
    paid_credits = int(user["paid_credits"])
    return {
        "user": {
            **dict(user),
            "free_credits": max(0, credits - paid_credits),
        },
        "lots": [dict(row) for row in lots],
        "grants": list_credit_grants(user_id),
        "transactions": [dict(row) for row in transactions],
        "payments": [dict(row) for row in orders],
    }


# ---------------------------------------------------------------------------
# 매출과 비용
# ---------------------------------------------------------------------------
def _setting_float(key: str) -> float | None:
    raw = (auth.get_site_setting(key) or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def get_payment_fee_rate() -> float:
    value = _setting_float("payment_fee_rate")
    return 3.5 if value is None else value


def get_usd_krw_rate() -> float | None:
    value = _setting_float("usd_krw_rate")
    return value if value else None


def _money(conn, since: str | None) -> dict:
    approved_filter = "" if since is None else " AND approved_at >= ?"
    cancelled_filter = "" if since is None else " AND cancelled_at >= ?"
    params: tuple = () if since is None else (since,)
    paid = conn.execute(
        f"""SELECT COALESCE(SUM(amount), 0) AS krw, COUNT(*) AS orders
              FROM payments
             WHERE status IN ('paid', 'cancelled') AND approved_at IS NOT NULL{approved_filter}""",
        params,
    ).fetchone()
    cancelled = conn.execute(
        f"""SELECT COALESCE(SUM(amount), 0) AS krw, COUNT(*) AS orders
              FROM payments
             WHERE status = 'cancelled' AND cancelled_at IS NOT NULL{cancelled_filter}""",
        params,
    ).fetchone()
    return {
        "paid_krw": int(paid["krw"]),
        "paid_orders": int(paid["orders"]),
        "cancelled_krw": int(cancelled["krw"]),
        "cancelled_orders": int(cancelled["orders"]),
    }


def _with_net(money: dict, cost_usd: float, fee_rate: float) -> dict:
    gross = money["paid_krw"] - money["cancelled_krw"]
    fee = round(max(0, gross) * fee_rate / 100)
    return {
        **money,
        "fee_krw": fee,
        "net_krw": gross - fee,
        "cost_usd": round(cost_usd, 6),
    }


def _cost(conn, cost_fn: CostFn, since: str | None) -> float:
    period = "" if since is None else " AND created_at >= ?"
    params: tuple = () if since is None else (since,)
    rows = conn.execute(
        f"""SELECT model,
                   COALESCE(SUM(input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens,
                   COALESCE(SUM(thinking_tokens), 0) AS thinking_tokens
              FROM messages
             WHERE role = 'assistant'{period}
             GROUP BY model""",
        params,
    ).fetchall()
    return sum(
        cost_fn(row["model"], int(row["input_tokens"]), int(row["output_tokens"]), int(row["thinking_tokens"]))
        for row in rows
    )


def get_revenue_stats(
    cost_fn: CostFn,
    *,
    now: datetime | None = None,
    daily_days: int = 30,
) -> dict:
    """이번 달(KST)과 누적의 결제·취소·수수료·순매출, LLM 비용, 미사용 이용권.

    결제는 승인 시각, 취소는 취소 시각에 잡는다. 수수료는 설정한 비율로 낸
    추정치다. 비용은 기록된 토큰 수에 모델 단가를 곱한 값(USD)이다.
    """
    now = _now(now)
    now_kst = now.astimezone(KST)
    month_start = _sql_time(now_kst.replace(day=1, hour=0, minute=0, second=0, microsecond=0))
    today_kst = now_kst.replace(hour=0, minute=0, second=0, microsecond=0)
    daily_start_kst = today_kst - timedelta(days=daily_days - 1)
    daily_since = _sql_time(daily_start_kst)
    fee_rate = get_payment_fee_rate()
    now_sql = _sql_time(now)

    conn = auth._get_conn()
    month = _with_net(_money(conn, month_start), _cost(conn, cost_fn, month_start), fee_rate)
    total = _with_net(_money(conn, None), _cost(conn, cost_fn, None), fee_rate)

    days: dict[str, dict] = {}
    for offset in range(daily_days):
        day = (daily_start_kst + timedelta(days=offset)).date().isoformat()
        days[day] = {"date": day, "paid_krw": 0, "cancelled_krw": 0, "cost_usd": 0.0}
    for row in conn.execute(
        """SELECT date(approved_at, '+9 hours') AS day, COALESCE(SUM(amount), 0) AS krw
             FROM payments
            WHERE status IN ('paid', 'cancelled') AND approved_at >= ?
            GROUP BY day""",
        (daily_since,),
    ).fetchall():
        if row["day"] in days:
            days[row["day"]]["paid_krw"] = int(row["krw"])
    for row in conn.execute(
        """SELECT date(cancelled_at, '+9 hours') AS day, COALESCE(SUM(amount), 0) AS krw
             FROM payments
            WHERE status = 'cancelled' AND cancelled_at >= ?
            GROUP BY day""",
        (daily_since,),
    ).fetchall():
        if row["day"] in days:
            days[row["day"]]["cancelled_krw"] = int(row["krw"])
    for row in conn.execute(
        """SELECT date(created_at, '+9 hours') AS day, model,
                  COALESCE(SUM(input_tokens), 0) AS input_tokens,
                  COALESCE(SUM(output_tokens), 0) AS output_tokens,
                  COALESCE(SUM(thinking_tokens), 0) AS thinking_tokens
             FROM messages
            WHERE role = 'assistant' AND created_at >= ?
            GROUP BY day, model""",
        (daily_since,),
    ).fetchall():
        if row["day"] in days:
            days[row["day"]]["cost_usd"] += cost_fn(
                row["model"],
                int(row["input_tokens"]),
                int(row["output_tokens"]),
                int(row["thinking_tokens"]),
            )

    # 탈퇴 계정의 lot 은 잔액이 0 으로 내려갔어도 행이 남아 있으므로 뺀다.
    credits = conn.execute(
        """SELECT COALESCE(SUM(l.remaining), 0) AS outstanding,
                  COALESCE(SUM(CASE WHEN l.expires_at <= ? THEN l.remaining ELSE 0 END), 0) AS expiring_7d,
                  COALESCE(SUM(CASE WHEN l.expires_at <= ? THEN l.remaining ELSE 0 END), 0) AS expiring_30d
             FROM credit_lots l
             JOIN users u ON u.id = l.user_id
            WHERE l.remaining > 0 AND l.expires_at > ? AND u.deleted_at IS NULL""",
        (
            _sql_time(now + timedelta(days=7)),
            _sql_time(now + timedelta(days=30)),
            now_sql,
        ),
    ).fetchone()
    free = conn.execute(
        """SELECT COALESCE(SUM(MAX(0, credits - paid_credits)), 0) AS free
             FROM users WHERE deleted_at IS NULL"""
    ).fetchone()
    conn.close()

    daily = []
    for day in days.values():
        day["cost_usd"] = round(day["cost_usd"], 6)
        daily.append(day)
    return {
        "period": now_kst.strftime("%Y-%m"),
        "fee_rate": fee_rate,
        "usd_krw_rate": get_usd_krw_rate(),
        "month": month,
        "total": total,
        "daily": daily,
        "credits": {
            "outstanding_paid": int(credits["outstanding"]),
            "expiring_7d": int(credits["expiring_7d"]),
            "expiring_30d": int(credits["expiring_30d"]),
            "outstanding_free": int(free["free"]),
        },
    }


# ---------------------------------------------------------------------------
# 확인할 것
# ---------------------------------------------------------------------------
def get_attention_items(
    *,
    unlimited: bool,
    models: list[dict],
    payments_configured: bool,
    qdrant_ok: bool | None,
    now: datetime | None = None,
) -> list[dict]:
    """운영자가 지금 봐야 하는 항목. 오류(error)가 경고(warn)보다 앞에 온다."""
    now = _now(now)
    now_kst = now.astimezone(KST)
    items: list[dict] = []

    conn = auth._get_conn()
    failed = conn.execute(
        """SELECT COUNT(*) AS count FROM chat_turns
            WHERE status IN ('error', 'partial_error') AND created_at >= ?""",
        (_sql_time(now - timedelta(hours=24)),),
    ).fetchone()["count"]
    stuck = conn.execute(
        "SELECT COUNT(*) AS count FROM chat_turns WHERE status = 'pending' AND created_at < ?",
        (_sql_time(now - timedelta(minutes=15)),),
    ).fetchone()["count"]
    ungranted = conn.execute(
        "SELECT COUNT(*) AS count FROM payments WHERE status = 'paid' AND COALESCE(granted, 0) = 0"
    ).fetchone()["count"]
    period = now_kst.strftime("%Y-%m")
    refilled = conn.execute(
        "SELECT 1 FROM monthly_credit_refills WHERE period = ?", (period,)
    ).fetchone()
    conn.close()

    if ungranted:
        items.append({
            "key": "ungranted_orders",
            "level": "error",
            "count": ungranted,
            "text": f"결제 완료됐는데 이용권이 지급되지 않은 주문 {ungranted}건",
            "tab": "payments",
            "filter": "ungranted",
        })
    unavailable = [m for m in models if not m.get("available")]
    if models and len(unavailable) == len(models):
        items.append({
            "key": "models_all_off",
            "level": "error",
            "text": "사용할 수 있는 답변 모델이 없어 질문을 받지 못합니다",
            "tab": "models",
        })
    elif unavailable:
        labels = ", ".join(str(m.get("label") or m.get("id")) for m in unavailable)
        items.append({
            "key": "models_off",
            "level": "warn",
            "count": len(unavailable),
            "text": f"꺼져 있거나 키가 없는 모델: {labels}",
            "tab": "models",
        })
    if qdrant_ok is False:
        items.append({
            "key": "qdrant_down",
            "level": "error",
            "text": "검색 DB(Qdrant) 상태 확인 실패",
            "tab": "overview",
        })
    if failed:
        items.append({
            "key": "failed_turns",
            "level": "warn",
            "count": failed,
            "text": f"최근 24시간 답변 실패 {failed}건",
            "tab": "turns",
            "filter": "failed",
        })
    if stuck:
        items.append({
            "key": "stuck_turns",
            "level": "warn",
            "count": stuck,
            "text": f"15분 넘게 끝나지 않은 질문 {stuck}건",
            "tab": "turns",
            "filter": "pending",
        })
    if unlimited:
        items.append({
            "key": "unlimited",
            "level": "warn",
            "text": "무제한 모드 켜짐: 이용권이 차감되지 않고 이용권 사용 내역도 남지 않습니다",
            "tab": "settings",
        })
    if not payments_configured:
        items.append({
            "key": "payments_unconfigured",
            "level": "warn",
            "text": "나이스페이 키가 없어 결제를 받을 수 없습니다",
            "tab": "payments",
        })
    if (
        now_kst.day >= 2
        and not refilled
        and auth.get_site_setting("manual_refill_period") != period
        and auth.get_monthly_refill_credits() > 0
    ):
        items.append({
            "key": "refill_missing",
            "level": "warn",
            "text": f"{period} 월 기본 제공량 지급 기록이 없습니다",
            "tab": "settings",
        })

    order = {"error": 0, "warn": 1}
    items.sort(key=lambda item: order.get(item["level"], 2))
    return items


# ---------------------------------------------------------------------------
# 검색 데이터
# ---------------------------------------------------------------------------
def read_crawl_meta(path: Path | str = CRAWL_META_PATH) -> dict | None:
    """크롤러가 남긴 data/raw/crawl_meta.json. 파일이 없으면 None."""
    path = Path(path)
    try:
        with path.open(encoding="utf-8") as file:
            meta = json.load(file)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"invalid": True}
    if not isinstance(meta, dict):
        return {"invalid": True}
    try:
        failed = int(meta.get("failed_count") or 0)
        total = int(meta.get("total_count") or 0)
    except (TypeError, ValueError):
        return {"invalid": True}
    return {
        "crawled_at": str(meta.get("crawled_at") or "") or None,
        "failed_count": failed,
        "total_count": total,
    }
