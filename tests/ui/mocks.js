export const collections = [
  { key: "rules", label: "규정", description: "2026 대회 규정 전체 (Formula/Baja/EV)" },
  { key: "qna", label: "Q&A", description: "KSAE Q&A 게시판 질의응답" },
  { key: "kb", label: "AARK", description: "AARK 익명톡방 (2025년 2월 ~ 2026년 7월)" },
];

export const users = [
  {
    id: 1,
    name: "김피트",
    email: "pit@example.com",
    picture: null,
    credits: 18,
    paid_credits: 10,
    free_credits: 8,
    created_at: "2026-07-01 03:00:00",
    last_active_at: "2026-08-07 02:10:00",
    questions: 7,
    errors: 1,
    input_tokens: 12400,
    output_tokens: 3820,
    thinking_tokens: 2100,
    cost_usd: 0.063,
    paid_krw: 3000,
    orders: 1,
    next_expiry: "2026-11-04 05:01:00",
    model_usage: [
      { model: "gemini-3.7-flash", input_tokens: 12400, output_tokens: 3820, thinking_tokens: 2100, message_count: 7 },
    ],
  },
  {
    id: 2,
    name: "이포뮬러",
    email: "formula@example.com",
    picture: null,
    credits: 3,
    paid_credits: 0,
    free_credits: 3,
    created_at: "2026-07-12 03:00:00",
    last_active_at: "2026-08-02 09:00:00",
    questions: 3,
    errors: 0,
    input_tokens: 2800,
    output_tokens: 910,
    thinking_tokens: 420,
    cost_usd: 0.014,
    paid_krw: 0,
    orders: 0,
    next_expiry: null,
    model_usage: [
      { model: "gemini-3.6-flash", input_tokens: 2800, output_tokens: 910, thinking_tokens: 420, message_count: 3 },
    ],
  },
];

export const userDetail = {
  user: { id: 1, name: "김피트", email: "pit@example.com", credits: 18, paid_credits: 10, free_credits: 8 },
  lots: [
    { order_id: "PB20260806A1B2C3D4", quantity: 30, remaining: 10, expires_at: "2026-11-04 05:01:00", created_at: "2026-08-06 05:01:00" },
  ],
  grants: [
    { id: 5, amount: 3, reason: "장애 보상", bulk_id: null, revoked_amount: 0, revoked_at: null, created_at: "2026-08-05 03:00:00" },
    { id: 4, amount: 5, reason: "베타 참여", bulk_id: "b1", revoked_amount: 2, revoked_at: "2026-08-04 03:00:00", created_at: "2026-08-01 03:00:00" },
  ],
  transactions: [
    { amount: 3, type: "admin_grant", memo: "관리자 지급 · 장애 보상", created_at: "2026-08-05 03:00:00" },
    { amount: -1, type: "usage", memo: "질문", created_at: "2026-08-04 03:00:00" },
    { amount: 30, type: "purchase", memo: "이용권 구매 (30장)", created_at: "2026-08-06 05:01:00" },
  ],
  payments: [],
};

export const modelCatalog = {
  "gemini-3.7-flash": { label: "Gemini 3.7 Flash", pricing: { input: 1.5, output: 7.5, thinking: 7.5 } },
  "gemini-3.6-flash": { label: "Gemini 3.6 Flash", pricing: { input: 1.5, output: 7.5, thinking: 7.5 } },
  "gemini-3.5-flash": { label: "Gemini 3.5 Flash", pricing: { input: 1.5, output: 7.5, thinking: 7.5 } },
  "gemini-3-pro": { label: "Gemini Pro (Latest, 사용 안 함)", pricing: { input: 2.5, output: 15, thinking: 15 } },
};

const chainModel = (id, role) => ({
  id,
  label: modelCatalog[id].label,
  role,
  provider: "gemini",
  provider_available: true,
  admin_enabled: true,
  available: true,
  healthy: null,
  resolved_model: null,
});

export const adminModels = [
  chainModel("gemini-3.7-flash", "primary"),
  chainModel("gemini-3.6-flash", "fallback"),
  chainModel("gemini-3.5-flash", "fallback"),
];

export const adminOverview = {
  period: "30d",
  users: { total_users: 28, active_users: 17, new_users: 6, current_credits: 412, low_credit_users: 4 },
  activity: { questions: 186, answers: 181, credits_used: 186, credits_refunded: 5 },
  reliability: {
    tracked_turns: 186,
    successful_turns: 183,
    fallback_turns: 7,
    failed_turns: 3,
    pending_turns: 0,
    degraded_retrieval_turns: 4,
    avg_first_token_ms: 1280,
    avg_total_ms: 8340,
    success_rate: 98.4,
    fallback_rate: 3.8,
  },
  tokens: { input_tokens: 15200, output_tokens: 4730, thinking_tokens: 2520, total_tokens: 22450, estimated_cost_usd: 0.42 },
  models: [
    { model: "gemini-3.7-flash", label: "Gemini 3.7 Flash", message_count: 176, input_tokens: 14200, output_tokens: 4400, thinking_tokens: 2300, estimated_cost_usd: 0.31 },
    { model: "gemini-3.6-flash", label: "Gemini 3.6 Flash", message_count: 7, input_tokens: 1000, output_tokens: 330, thinking_tokens: 220, estimated_cost_usd: 0.11 },
  ],
  daily: [
    { date: "2026-08-01", questions: 8, active_users: 5 },
    { date: "2026-08-02", questions: 12, active_users: 7 },
    { date: "2026-08-03", questions: 6, active_users: 4 },
    { date: "2026-08-04", questions: 15, active_users: 9 },
    { date: "2026-08-05", questions: 9, active_users: 6 },
    { date: "2026-08-06", questions: 18, active_users: 10 },
    { date: "2026-08-07", questions: 14, active_users: 8 },
  ],
};

export const attentionItems = [
  { key: "ungranted_orders", level: "error", count: 1, text: "결제 완료됐는데 이용권이 지급되지 않은 주문 1건", tab: "payments", filter: "ungranted" },
  { key: "failed_turns", level: "warn", count: 3, text: "최근 24시간 답변 실패 3건", tab: "turns", filter: "failed" },
  { key: "unlimited", level: "warn", text: "무제한 모드 켜짐: 이용권이 차감되지 않고 이용권 사용 내역도 남지 않습니다", tab: "settings" },
];

const revenueDays = Array.from({ length: 30 }, (_, index) => {
  const day = new Date(Date.UTC(2026, 6, 9 + index)).toISOString().slice(0, 10);
  return { date: day, paid_krw: 0, cancelled_krw: 0, cost_usd: index % 3 === 0 ? 0.031 : 0 };
});
revenueDays[28] = { ...revenueDays[28], paid_krw: 3000, cost_usd: 0.052 };
revenueDays[10] = { ...revenueDays[10], paid_krw: 1000, cancelled_krw: 1000 };

export const adminRevenue = {
  period: "2026-08",
  fee_rate: 3.5,
  usd_krw_rate: null,
  month: { paid_krw: 23000, paid_orders: 4, cancelled_krw: 3000, cancelled_orders: 1, fee_krw: 700, net_krw: 19300, cost_usd: 0.42 },
  total: { paid_krw: 51000, paid_orders: 9, cancelled_krw: 3000, cancelled_orders: 1, fee_krw: 1680, net_krw: 46320, cost_usd: 1.87 },
  daily: revenueDays,
  credits: { outstanding_paid: 140, expiring_7d: 10, expiring_30d: 30, outstanding_free: 272 },
};

export const adminFreshness = {
  search: {
    available: true,
    checked_at: "2026-08-07 03:00:00",
    qna_latest_date: "2026-08-05",
    qna_latest_error: false,
    collections: [
      { key: "rules-formula-vehicle-technical-2026", label: "규정 Formula - 차량기술규정 (2026)", collection: "ksae-rules-formula-vehicle-technical-2026-v2", points: 812 },
      { key: "qna", label: "Q&A", collection: "ksae-qna", points: 4210 },
      { key: "kb", label: "AARK", collection: "ksae-aark-kb", points: 1530 },
    ],
  },
  crawl: null,
};

export const adminTurns = [
  {
    id: "t1",
    session_id: 10,
    user_id: 1,
    user_name: "김피트",
    user_email: "pit@example.com",
    session_title: "Formula 지상고 기준",
    status: "error",
    retrieval_status: "ok",
    error_provider: "gemini",
    error_code: "rate_limit",
    error_message: "429 RESOURCE_EXHAUSTED. Please retry in 47s.",
    attempted_models: ["gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash"],
    resolved_model: null,
    retrieval_ms: 420,
    first_token_ms: null,
    total_ms: 3100,
    credit_refunded: 1,
    created_at: "2026-08-07 02:10:00",
  },
  {
    id: "t2",
    session_id: 10,
    user_id: 1,
    user_name: "김피트",
    user_email: "pit@example.com",
    session_title: "Formula 지상고 기준",
    status: "success_fallback",
    retrieval_status: "partial",
    error_provider: "gemini",
    error_code: "rate_limit",
    error_message: "primary model failed; fallback used",
    attempted_models: ["gemini-3.7-flash", "gemini-3.6-flash"],
    resolved_model: "gemini-3.6-flash",
    retrieval_ms: 380,
    first_token_ms: 2100,
    total_ms: 9800,
    credit_refunded: 0,
    created_at: "2026-08-06 11:45:00",
  },
];

const payment = (fields) => ({
  goods_name: "PitBot 이용권",
  method: "card",
  unit_price: 100,
  user_id: 1,
  user_email: "pit@example.com",
  tid: null,
  granted: null,
  reclaimed: null,
  cancel_reason: null,
  cancelled_at: null,
  approved_at: null,
  fail_reason: null,
  lot_quantity: null,
  lot_remaining: null,
  lot_expires_at: null,
  reclaimable: 0,
  refund: { eligible: false, code: "not_paid", deadline: null },
  ...fields,
});

export const adminPayments = [
  payment({
    order_id: "PB20260806A1B2C3D4",
    quantity: 30,
    amount: 3000,
    status: "paid",
    created_at: "2026-08-06 05:00:00",
    approved_at: "2026-08-06 05:01:00",
    tid: "nicepay-tid-0001",
    granted: 30,
    lot_quantity: 30,
    lot_remaining: 30,
    lot_expires_at: "2026-11-04 05:01:00",
    reclaimable: 30,
    refund: { eligible: true, code: "eligible", deadline: "2026-08-13 05:01:00" },
  }),
  payment({
    order_id: "PB20260720E5F6G7H8",
    quantity: 20,
    amount: 2000,
    status: "paid",
    created_at: "2026-07-20 05:00:00",
    approved_at: "2026-07-20 05:01:00",
    tid: "nicepay-tid-0002",
    granted: 20,
    lot_quantity: 20,
    lot_remaining: 12,
    lot_expires_at: "2026-10-18 05:01:00",
    reclaimable: 10,
    refund: { eligible: false, code: "window_passed", deadline: "2026-07-27 05:01:00" },
  }),
  payment({
    order_id: "PB20260718I9J0K1L2",
    quantity: 10,
    amount: 1000,
    status: "cancelled",
    created_at: "2026-07-18 05:00:00",
    approved_at: "2026-07-18 05:01:00",
    cancelled_at: "2026-07-19 01:00:00",
    cancel_reason: "관리자 취소",
    tid: "nicepay-tid-0003",
    granted: 10,
    reclaimed: 10,
  }),
  payment({
    order_id: "PB20260717M3N4O5P6",
    quantity: 10,
    amount: 1000,
    status: "failed",
    user_id: 2,
    user_email: "formula@example.com",
    created_at: "2026-07-17 05:00:00",
    fail_reason: "카드 한도 초과",
  }),
];

export const adminSettings = {
  default_credits: "15",
  monthly_refill_credits: "20",
  low_credit_threshold: "5",
  unlimited_credits: "false",
  credit_unit_price: "100",
  credit_max_quantity: "1000",
  credit_validity_days: "90",
  payment_fee_rate: "3.5",
  usd_krw_rate: "",
};

// 판매자 정보. 화면 배치를 실제와 같게 보려고 길이만 실제 값과 비슷하게 맞춘 가짜 값이다.
const sellerInfo = {
  biz_name: "테스트코딩상회입니다",
  biz_owner: "홍길동",
  biz_reg_no: "123-45-67890",
  biz_mail_order_no: "제2026-서울강남-0001호",
  biz_address: "서울특별시 강남구 테헤란로12번길 34, 567호",
  biz_tel: "010-1234-5678",
  biz_email: "help@example.com",
  biz_hosting: "한국오라클 유한회사",
};

export async function installChatMocks(page) {
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (path === "/api/me") return route.fulfill({ json: { user: { id: 1, name: "김피트", email: "pit@example.com", picture: null, credits: 18, is_admin: true }, low_credit_threshold: 5, unlimited_credits: false } });
    if (path === "/api/account/stats") return route.fulfill({ json: { stats: { conversation_count: 12, question_count: 37, credits_used: 35, credits_refunded: 2, input_tokens: 123456, output_tokens: 23456, thinking_tokens: 7890 } } });
    if (path === "/api/collections") return route.fulfill({ json: { collections } });
    if (path === "/api/policy") return route.fulfill({ json: { business: sellerInfo, payment: null } });
    if (path === "/api/sessions") return route.fulfill({ json: { sessions: [{ id: 10, title: "Formula 지상고 기준" }] } });
    if (path === "/api/transactions") return route.fulfill({ json: { transactions: [
      { amount: -1, type: "usage", memo: "질문 (Gemini Pro (Latest))", created_at: "2026-08-14T03:00:00" },
      { amount: 1, type: "refund", memo: "오류 환불 (Gemini Pro (Latest))", created_at: "2026-08-14T03:01:00" },
    ] } });
    if (path === "/api/account" && request.method() === "DELETE") return route.fulfill({ json: { ok: true } });
    if (path === "/api/chat") {
      const sources = [{ source: "2026 Formula 규정", score: 0.91, url: "https://example.com/rule", content: "차량의 지상고 측정 조건에 관한 근거입니다." }];
      const body = [
        `event: sources\ndata: ${JSON.stringify(sources)}\n\n`,
        `event: fallback\ndata: ${JSON.stringify({ from: "gemini-3-flash", to: "gemini-3-pro" })}\n\n`,
        `event: token\ndata: ${JSON.stringify("결론부터 말하면, 측정 조건을 먼저 확인해야 합니다.")}\n\n`,
        `event: credits\ndata: ${JSON.stringify({ remaining: 17 })}\n\n`,
        `event: session\ndata: ${JSON.stringify({ session_id: 11 })}\n\n`,
        "event: done\ndata: {}\n\n",
      ].join("");
      return route.fulfill({ status: 200, headers: { "content-type": "text/event-stream", "x-credits-remaining": "17" }, body });
    }
    if (/\/api\/sessions\/\d+\/messages/.test(path)) return route.fulfill({ json: { messages: [] } });
    if (/\/api\/sessions\/\d+/.test(path) && request.method() === "DELETE") return route.fulfill({ json: { ok: true } });
    if (path === "/api/auth/logout") return route.fulfill({ json: { ok: true } });
    return route.fulfill({ status: 404, json: { error: `Unhandled mock: ${path}` } });
  });
}

export async function installAdminMocks(page, options = {}) {
  const settings = { ...adminSettings, ...sellerInfo, ...(options.settings || {}) };
  const models = options.models || adminModels;
  const fail = new Set(options.fail || []);
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();
    if (fail.has(path)) return route.fulfill({ status: 500, json: { error: "테스트 장애" } });
    if (path === "/api/admin/check") return route.fulfill({ json: { admin: true, email: "admin@example.com" } });
    if (path === "/api/admin/overview") return route.fulfill({ json: { overview: { ...adminOverview, period: url.searchParams.get("period") || "30d" } } });
    if (path === "/api/admin/attention") return route.fulfill({ json: { items: options.attention || attentionItems } });
    if (path === "/api/admin/revenue") return route.fulfill({ json: { revenue: adminRevenue } });
    if (path === "/api/admin/freshness") return route.fulfill({ json: adminFreshness });
    if (path === "/api/admin/users") return route.fulfill({ json: { users, period: url.searchParams.get("period") || "30d" } });
    if (path === "/api/admin/users/1/detail") return route.fulfill({ json: userDetail });
    if (/\/api\/admin\/users\/\d+\/detail$/.test(path)) return route.fulfill({ json: { ...userDetail, lots: [], grants: [], transactions: [] } });
    if (/\/api\/admin\/users\/\d+\/grants$/.test(path) && method === "POST") return route.fulfill({ json: { ok: true, grant_id: 6, credits: 23, paid_credits: 10 } });
    if (/\/api\/admin\/grants\/\d+\/revoke$/.test(path) && method === "POST") return route.fulfill({ json: { ok: true, user_id: 1, revoked: 3, granted: 3, credits: 15, paid_credits: 10 } });
    if (path === "/api/admin/credits/grant-all" && method === "POST") return route.fulfill({ json: { ok: true, affected_users: 2, total_credits: 2 * request.postDataJSON().amount, bulk_id: "b2" } });
    if (path === "/api/admin/models") return route.fulfill({ json: { models, catalog: modelCatalog, primary: "gemini-3.7-flash" } });
    if (path === "/api/admin/settings" && method === "GET") return route.fulfill({ json: { settings } });
    if (path === "/api/admin/settings" && method === "PATCH") {
      const body = request.postDataJSON();
      const saved = [];
      for (const [key, value] of Object.entries(body)) {
        if (key === "business") {
          Object.assign(settings, value);
          saved.push(...Object.keys(value));
        } else {
          settings[key] = value === null ? "" : String(value);
          saved.push(key);
        }
      }
      return route.fulfill({ json: { ok: true, saved, settings } });
    }
    if (path === "/api/admin/turns") {
      const status = url.searchParams.get("status");
      const turns = adminTurns.filter((turn) => {
        if (status === "failed") return ["error", "partial_error"].includes(turn.status);
        if (status && status !== "problem") return turn.status === status;
        return true;
      });
      return route.fulfill({ json: { turns, total: turns.length } });
    }
    if (/^\/api\/admin\/payments\/[^/]+$/.test(path) && method === "GET") {
      const order = adminPayments.find((p) => p.order_id === decodeURIComponent(path.split("/").pop()));
      return order ? route.fulfill({ json: { payment: order } }) : route.fulfill({ status: 404, json: { error: "주문을 찾을 수 없습니다" } });
    }
    if (path === "/api/admin/payments") {
      const q = (url.searchParams.get("q") || "").toLowerCase();
      const status = url.searchParams.get("status") || "";
      const list = adminPayments.filter((p) => {
        if (q && !p.order_id.toLowerCase().includes(q) && !p.user_email.toLowerCase().includes(q)) return false;
        if (status === "ungranted") return p.status === "paid" && !p.granted;
        return !status || p.status === status;
      });
      return route.fulfill({ json: { payments: list } });
    }
    if (path === "/api/admin/sessions") return route.fulfill({ json: { sessions: [{ id: 10, title: "Formula 지상고 기준", user_name: "김피트", updated_at: "2026-08-01T03:00:00", deleted_at: null }] } });
    if (path === "/api/admin/users/1/sessions") return route.fulfill({ json: { sessions: [{ id: 10, title: "Formula 지상고 기준", user_name: "김피트", updated_at: "2026-08-01T03:00:00", deleted_at: null }] } });
    if (/\/api\/admin\/users\/\d+\/sessions/.test(path)) return route.fulfill({ json: { sessions: [] } });
    if (/\/api\/admin\/sessions\/\d+\/messages/.test(path)) return route.fulfill({ json: { messages: [{ id: 1, role: "user", content: "지상고 기준은?", created_at: "2026-08-01T03:00:00" }, { id: 2, role: "assistant", content: "측정 조건을 먼저 확인해야 합니다.", created_at: "2026-08-01T03:01:00", model: "gemini-3.6-flash", input_tokens: 100, output_tokens: 30, thinking_tokens: 12, sources: "[]" }] } });
    if (/\/api\/admin\/models\//.test(path) && method === "PATCH") return route.fulfill({ json: { ok: true } });
    if (path === "/api/admin/credits/monthly-refill" && method === "POST") return route.fulfill({ json: { ok: true, target_credits: 24, affected_users: 1, total_credits: 21 } });
    return route.fulfill({ status: 404, json: { error: `Unhandled mock: ${path}` } });
  });
}

export async function setThemeBeforeLoad(page, theme) {
  await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
}
