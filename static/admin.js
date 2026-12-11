const themeToggle = document.getElementById("theme-toggle");
const usersTbody = document.getElementById("users-tbody");
const userSearch = document.getElementById("user-search");
const userFilter = document.getElementById("user-filter");
const convUserSelect = document.getElementById("conv-user-select");
const convSessionList = document.getElementById("conv-session-list");
const convMessages = document.getElementById("conv-messages");

let allUsers = [];
let usersError = null;
let allModels = [];
let modelsError = null;
let modelCatalog = {};
let primaryModelKey = null;
let usdKrwRate = null;
let lowCreditThreshold = 5;
let sortColumn = null;
let sortDirection = "asc";
let overviewPeriod = "30d";
let userPeriod = "30d";
let lastOverview = null;
let lastRevenue = null;
let openUserId = null;
const userDetails = new Map();

const PERIOD_LABEL = { "7d": "7일", "30d": "30일", all: "누적" };

// ---------------------------------------------------------------------------
// Theme (reused from script.js)
// ---------------------------------------------------------------------------
function initTheme() {
  const saved = localStorage.getItem("theme");
  const theme = saved || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  document.documentElement.setAttribute("data-theme", theme);
  renderThemeToggle(theme);
}

function setTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("theme", theme);
  renderThemeToggle(theme);
}

function renderThemeToggle(theme) {
  const dark = theme === "dark";
  themeToggle.setAttribute("aria-label", dark ? "라이트 모드로 전환" : "다크 모드로 전환");
  themeToggle.innerHTML = dark
    ? '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>'
    : '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 15.2A8.5 8.5 0 0 1 8.8 4 8.5 8.5 0 1 0 20 15.2Z"/></svg>';
}

themeToggle.addEventListener("click", () => {
  const current = document.documentElement.getAttribute("data-theme");
  setTheme(current === "dark" ? "light" : "dark");
});

// ---------------------------------------------------------------------------
// Requests
// ---------------------------------------------------------------------------
class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

function errorText(data, status) {
  if (data && typeof data.error === "string") return data.error;
  if (status === 422) return "값이 허용 범위를 벗어났습니다";
  if (status === 403) return "관리자 권한이 필요합니다";
  return `요청에 실패했습니다 (${status})`;
}

// 응답 코드를 확인하지 않으면 403·500 본문이 "내역 없음"으로 그려진다.
async function api(url, { method, json } = {}) {
  const init = {};
  if (json !== undefined) {
    init.method = method || "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(json);
  } else if (method) {
    init.method = method;
  }
  let res;
  try {
    res = await fetch(url, init);
  } catch {
    throw new ApiError("서버에 연결하지 못했습니다", 0);
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) throw new ApiError(errorText(data, res.status), res.status);
  return data || {};
}

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------
function formatNumber(value) {
  return Number(value || 0).toLocaleString("ko-KR");
}

function formatCredits(value) {
  return `${formatNumber(value)}장`;
}

function formatKrw(value) {
  return `${formatNumber(Math.round(Number(value || 0)))}원`;
}

// 환율이 있으면 원, 없으면 달러 소수 둘째 자리. 비용은 어디서나 이 함수로만 쓴다.
function formatCost(usd) {
  const value = Number(usd || 0);
  if (usdKrwRate) {
    const krw = value * usdKrwRate;
    return krw > 0 && krw < 1 ? "1원 미만" : formatKrw(krw);
  }
  return value > 0 && value < 0.01 ? "$0.01 미만" : `$${value.toFixed(2)}`;
}

function formatTokens(input, output, thinking) {
  return `입력 ${formatNumber(input)} · 출력 ${formatNumber(output)} · 추론 ${formatNumber(thinking)}`;
}

function formatDuration(value) {
  if (value === null || value === undefined) return "—";
  const milliseconds = Number(value);
  return milliseconds < 1000
    ? `${formatNumber(milliseconds)}ms`
    : `${(milliseconds / 1000).toFixed(1)}초`;
}

function parseUtc(value) {
  if (!value) return null;
  const text = String(value).replace(" ", "T");
  const hasZone = /([zZ]|[+-]\d{2}:?\d{2})$/.test(text);
  const date = new Date(hasZone ? text : `${text}Z`);
  return Number.isNaN(date.getTime()) ? null : date;
}

function pad(value) {
  return String(value).padStart(2, "0");
}

function formatDate(value) {
  const d = parseUtc(value);
  return d ? `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` : "—";
}

function formatMinute(value) {
  const d = parseUtc(value);
  return d ? `${formatDate(value)} ${pad(d.getHours())}:${pad(d.getMinutes())}` : "—";
}

function formatLocal(value) {
  const d = parseUtc(value);
  return d ? `${formatMinute(value)}:${pad(d.getSeconds())}` : "";
}

function formatRelative(value) {
  const d = parseUtc(value);
  if (!d) return "—";
  const sec = Math.floor((Date.now() - d.getTime()) / 1000);
  if (sec < 60) return "방금 전";
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}분 전`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr}시간 전`;
  const days = Math.floor(hr / 24);
  if (days < 30) return `${days}일 전`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months}개월 전`;
  return `${Math.floor(months / 12)}년 전`;
}

function escapeHtml(value) {
  const div = document.createElement("div");
  div.textContent = value === null || value === undefined ? "" : String(value);
  return div.innerHTML;
}

function escapeAttr(value) {
  return String(value ?? "").replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/'/g, "&#39;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function modelLabel(key) {
  if (!key) return "미기록";
  return modelCatalog[key]?.label || key;
}

function tokenCost(model, input, output, thinking) {
  const entry = modelCatalog[model] || modelCatalog[primaryModelKey];
  if (!entry) return null;
  const p = entry.pricing;
  return ((input || 0) * p.input + (output || 0) * p.output + (thinking || 0) * p.thinking) / 1_000_000;
}

function costText(usd) {
  return usd === null ? "" : ` · ${formatCost(usd)}`;
}

function messageRow(text, kind = "") {
  return `<p class="overview-${kind || "empty"}">${escapeHtml(text)}</p>`;
}

function tableMessage(colspan, text, error = false) {
  return `<tr><td colspan="${colspan}" class="table-message${error ? " error" : ""}">${escapeHtml(text)}</td></tr>`;
}

// ---------------------------------------------------------------------------
// Admin check
// ---------------------------------------------------------------------------
async function checkAdmin() {
  try {
    const res = await fetch("/api/admin/check");
    if (!res.ok) {
      window.location.href = "/";
      return false;
    }
    return true;
  } catch {
    window.location.href = "/";
    return false;
  }
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------
const loadedTabs = new Set(["overview"]);
const tabLoaders = {
  conversations: () => loadSessions(convUserSelect.value),
  turns: () => loadTurns(),
  payments: () => loadPayments(),
};

function activateAdminTab(tabName, { reload = false } = {}) {
  document.querySelectorAll(".admin-tab").forEach((tab) => {
    const active = tab.dataset.tab === tabName;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
    // 휴대폰에서는 탭 줄이 가로로 넘친다. 확인할 것에서 건너온 탭도 보이게 한다.
    if (active) tab.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
  // 결제는 열 때마다 새로 읽는다. 취소·승인이 다른 경로로 바뀌기 때문이다.
  if (tabName === "payments" || reload || !loadedTabs.has(tabName)) {
    loadedTabs.add(tabName);
    tabLoaders[tabName]?.();
  }
}

document.querySelectorAll(".admin-tab").forEach((tab) => {
  tab.addEventListener("click", () => activateAdminTab(tab.dataset.tab));
});

function goToTab(tab, filter) {
  if (tab === "turns") {
    document.getElementById("turn-status").value = filter || "problem";
    document.getElementById("turn-retrieval").value = "";
    document.getElementById("turn-date-from").value = "";
    document.getElementById("turn-date-to").value = "";
  }
  if (tab === "payments") {
    document.getElementById("payment-search").value = "";
    document.getElementById("payment-status").value = filter || "";
  }
  activateAdminTab(tab, { reload: true });
}

// ---------------------------------------------------------------------------
// Overview tab
// ---------------------------------------------------------------------------
async function loadAttention() {
  const list = document.getElementById("attention-list");
  try {
    const data = await api("/api/admin/attention");
    const items = data.items || [];
    if (!items.length) {
      list.innerHTML = '<li class="attention-clear">확인할 것이 없습니다.</li>';
      return;
    }
    list.innerHTML = items.map((item) => {
      const action = item.tab && item.tab !== "overview"
        ? `<button type="button" class="link-btn" data-tab-target="${escapeAttr(item.tab)}" data-filter="${escapeAttr(item.filter || "")}">보기</button>`
        : "";
      return `<li class="attention-item ${item.level === "error" ? "error" : "warn"}">
        <span class="attention-level">${item.level === "error" ? "오류" : "주의"}</span>
        <span class="attention-text">${escapeHtml(item.text)}</span>
        ${action}
      </li>`;
    }).join("");
    list.querySelectorAll("[data-tab-target]").forEach((button) => {
      button.addEventListener("click", () => goToTab(button.dataset.tabTarget, button.dataset.filter));
    });
  } catch (error) {
    list.innerHTML = `<li class="attention-failed">확인할 것 목록을 불러오지 못했습니다. ${escapeHtml(error.message)}</li>`;
  }
}

function renderAdminOverview(overview) {
  const el = document.getElementById("usage-summary");
  if (!el || !overview) return;
  const users = overview.users || {};
  const activity = overview.activity || {};
  const reliability = overview.reliability || {};
  const tokens = overview.tokens || {};
  const activeUsers = Number(users.active_users || 0);
  const questions = Number(activity.questions || 0);
  const questionsPerUser = activeUsers ? (questions / activeUsers).toFixed(1) : "—";
  const successRate = reliability.success_rate === null || reliability.success_rate === undefined
    ? "—"
    : `${reliability.success_rate}%`;
  const fallbackRate = reliability.fallback_rate === null || reliability.fallback_rate === undefined
    ? "—"
    : `${reliability.fallback_rate}%`;
  const modelCards = (overview.models || []).map((model) => `
    <article class="overview-model-card">
      <div><h4>${escapeHtml(model.label || model.model || "미기록 모델")}</h4><span>${formatNumber(model.message_count)}회 응답</span></div>
      <dl>
        <div><dt>입력</dt><dd>${formatNumber(model.input_tokens)}</dd></div>
        <div><dt>출력</dt><dd>${formatNumber(model.output_tokens)}</dd></div>
        <div><dt>추론</dt><dd>${formatNumber(model.thinking_tokens)}</dd></div>
        <div><dt>추정 비용</dt><dd>${formatCost(model.estimated_cost_usd)}</dd></div>
      </dl>
    </article>
  `).join("") || '<p class="overview-empty">선택한 기간의 모델 사용 기록이 없습니다.</p>';
  const maxQuestions = Math.max(1, ...(overview.daily || []).map((day) => Number(day.questions || 0)));
  const dailyBars = (overview.daily || []).map((day) => {
    const questionCount = Number(day.questions || 0);
    const height = questionCount ? Math.max(8, Math.round(questionCount * 100 / maxQuestions)) : 2;
    const shortDate = day.date.slice(5).replace("-", "/");
    return `<div class="activity-day" title="${escapeAttr(day.date)} · 질문 ${questionCount}회 · 사용자 ${formatNumber(day.active_users)}명">
      <span class="activity-value">${questionCount || ""}</span>
      <span class="activity-bar" style="height:${height}%"></span>
      <span class="activity-date" data-short="${escapeAttr(day.date.slice(-2))}">${shortDate}</span>
    </div>`;
  }).join("");

  el.innerHTML = `
    <div class="overview-kpi-grid">
      <article class="overview-card">
        <h3>사용자</h3><p class="overview-value">${formatNumber(users.total_users)}<span>명</span></p>
        <dl><div><dt>기간 활성</dt><dd>${formatNumber(users.active_users)}명</dd></div><div><dt>신규 가입</dt><dd>${formatNumber(users.new_users)}명</dd></div></dl>
      </article>
      <article class="overview-card">
        <h3>질문과 답변</h3><p class="overview-value">${formatNumber(activity.questions)}<span>회 질문</span></p>
        <dl><div><dt>저장된 답변</dt><dd>${formatNumber(activity.answers)}회</dd></div><div><dt>활성 사용자당</dt><dd>${questionsPerUser}회</dd></div></dl>
      </article>
      <article class="overview-card">
        <h3>답변 안정성</h3><p class="overview-value">${successRate}<span>성공</span></p>
        <dl><div><dt>오류</dt><dd>${formatNumber(reliability.failed_turns)}회</dd></div><div><dt>폴백</dt><dd>${formatNumber(reliability.fallback_turns)}회 · ${fallbackRate}</dd></div><div><dt>검색 저하</dt><dd>${formatNumber(reliability.degraded_retrieval_turns)}회</dd></div></dl>
      </article>
      <article class="overview-card">
        <h3>응답 속도</h3><p class="overview-value">${formatDuration(reliability.avg_first_token_ms)}<span>첫 응답</span></p>
        <dl><div><dt>전체 완료</dt><dd>${formatDuration(reliability.avg_total_ms)}</dd></div><div><dt>추적 요청</dt><dd>${formatNumber(reliability.tracked_turns)}회</dd></div><div><dt>처리 중</dt><dd>${formatNumber(reliability.pending_turns)}회</dd></div></dl>
      </article>
      <article class="overview-card">
        <h3>이용권</h3><p class="overview-value">${formatNumber(activity.credits_used)}<span>장 사용</span></p>
        <dl><div><dt>오류 환불</dt><dd>${formatCredits(activity.credits_refunded)}</dd></div><div><dt>현재 총 잔액</dt><dd>${formatCredits(users.current_credits)}</dd></div><div><dt>부족 사용자</dt><dd>${formatNumber(users.low_credit_users)}명</dd></div></dl>
      </article>
      <article class="overview-card">
        <h3>토큰과 비용</h3><p class="overview-value">${formatCost(tokens.estimated_cost_usd)}<span>추정 비용</span></p>
        <dl><div><dt>입력</dt><dd>${formatNumber(tokens.input_tokens)}</dd></div><div><dt>출력</dt><dd>${formatNumber(tokens.output_tokens)}</dd></div><div><dt>추론</dt><dd>${formatNumber(tokens.thinking_tokens)}</dd></div></dl>
      </article>
    </div>
    <div class="overview-detail-grid">
      <section class="overview-detail" aria-labelledby="activity-trend-title">
        <div class="overview-detail-title"><h3 id="activity-trend-title">최근 일별 질문</h3><span>KST · 최대 14일</span></div>
        <div class="activity-chart" role="img" aria-label="최근 일별 질문 수 막대 그래프">${dailyBars}</div>
      </section>
      <section class="overview-detail" aria-labelledby="model-cost-title">
        <div class="overview-detail-title"><h3 id="model-cost-title">모델별 토큰과 비용</h3><span>공급자 단가 기준 추정</span></div>
        <div class="overview-models">${modelCards}</div>
      </section>
    </div>
  `;
}

async function loadAdminOverview(period = overviewPeriod) {
  const el = document.getElementById("usage-summary");
  overviewPeriod = period;
  document.querySelectorAll(".overview-period button[data-period]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.period === period));
  });
  el.setAttribute("aria-busy", "true");
  try {
    const data = await api(`/api/admin/overview?period=${encodeURIComponent(period)}`);
    lastOverview = data.overview || {};
    renderAdminOverview(lastOverview);
  } catch (error) {
    el.innerHTML = messageRow(`운영 통계를 불러오지 못했습니다. ${error.message}`, "error");
  } finally {
    el.setAttribute("aria-busy", "false");
  }
}

document.querySelectorAll(".overview-period button[data-period]").forEach((button) => {
  button.addEventListener("click", () => loadAdminOverview(button.dataset.period));
});

function revenueCard(title, money, feeRate) {
  const margin = usdKrwRate
    ? `<div><dt>순매출 − 비용</dt><dd>${formatKrw(money.net_krw - money.cost_usd * usdKrwRate)}</dd></div>`
    : "";
  return `<article class="overview-card">
    <h3>${escapeHtml(title)}</h3><p class="overview-value">${formatKrw(money.net_krw)}<span>순매출</span></p>
    <dl>
      <div><dt>결제</dt><dd>${formatKrw(money.paid_krw)} · ${formatNumber(money.paid_orders)}건</dd></div>
      <div><dt>결제 취소</dt><dd>${formatKrw(money.cancelled_krw)} · ${formatNumber(money.cancelled_orders)}건</dd></div>
      <div><dt>수수료 ${escapeHtml(String(feeRate))}%</dt><dd>${formatKrw(money.fee_krw)}</dd></div>
      <div><dt>LLM 비용</dt><dd>${formatCost(money.cost_usd)}</dd></div>
      ${margin}
    </dl>
  </article>`;
}

function renderRevenue(revenue) {
  const el = document.getElementById("revenue-summary");
  if (!el || !revenue) return;
  const credits = revenue.credits || {};
  const days = (revenue.daily || [])
    .filter((day) => day.paid_krw || day.cancelled_krw || day.cost_usd)
    .reverse();
  const dailyTable = days.length
    ? `<table class="data-table compact-table">
        <thead><tr><th>날짜</th><th>결제</th><th>결제 취소</th><th>LLM 비용</th></tr></thead>
        <tbody>${days.map((day) => `<tr>
          <td>${escapeHtml(day.date)}</td>
          <td>${formatKrw(day.paid_krw)}</td>
          <td>${formatKrw(day.cancelled_krw)}</td>
          <td>${formatCost(day.cost_usd)}</td>
        </tr>`).join("")}</tbody>
      </table>`
    : '<p class="overview-empty">최근 30일 결제와 비용 기록이 없습니다.</p>';
  el.innerHTML = `
    <div class="revenue-grid">
      ${revenueCard(`이번 달 (${revenue.period})`, revenue.month || {}, revenue.fee_rate)}
      ${revenueCard("누적", revenue.total || {}, revenue.fee_rate)}
      <article class="overview-card">
        <h3>남은 구매 이용권</h3><p class="overview-value">${formatNumber(credits.outstanding_paid)}<span>장</span></p>
        <dl>
          <div><dt>7일 안에 만료</dt><dd>${formatCredits(credits.expiring_7d)}</dd></div>
          <div><dt>30일 안에 만료</dt><dd>${formatCredits(credits.expiring_30d)}</dd></div>
          <div><dt>무료 잔액 합계</dt><dd>${formatCredits(credits.outstanding_free)}</dd></div>
        </dl>
      </article>
    </div>
    <section class="overview-detail revenue-daily" aria-labelledby="revenue-daily-title">
      <div class="overview-detail-title"><h3 id="revenue-daily-title">일별 결제와 비용</h3><span>KST · 최근 30일 중 기록 있는 날</span></div>
      ${dailyTable}
    </section>
  `;
}

async function loadRevenue() {
  const el = document.getElementById("revenue-summary");
  try {
    const data = await api("/api/admin/revenue");
    lastRevenue = data.revenue || null;
    renderRevenue(lastRevenue);
  } catch (error) {
    el.innerHTML = messageRow(`매출과 비용을 불러오지 못했습니다. ${error.message}`, "error");
  }
}

function renderFreshness(data) {
  const el = document.getElementById("freshness-summary");
  const search = data.search || {};
  const crawl = data.crawl;
  let crawlText = "없음";
  if (crawl && crawl.invalid) crawlText = "읽을 수 없음";
  else if (crawl) crawlText = `${formatMinute(crawl.crawled_at)} · ${formatNumber(crawl.total_count)}건 · 실패 ${formatNumber(crawl.failed_count)}건`;
  const latest = search.qna_latest_date || (search.qna_latest_error ? "확인 실패" : "없음");
  const rows = (search.collections || []).map((entry) => {
    let points = `${formatNumber(entry.points)}개`;
    if (entry.missing) points = "없음";
    else if (entry.error) points = "확인 실패";
    return `<tr class="${entry.missing || entry.error ? "is-problem" : ""}">
      <td>${escapeHtml(entry.label)}<span class="cell-sub">${escapeHtml(entry.collection)}</span></td>
      <td>${points}</td>
    </tr>`;
  }).join("");
  const collections = search.available === false
    ? '<p class="overview-error">검색 DB에 연결하지 못했습니다.</p>'
    : `<table class="data-table compact-table"><thead><tr><th>컬렉션</th><th>포인트</th></tr></thead><tbody>${rows}</tbody></table>`;
  el.innerHTML = `
    <div class="freshness-grid">
      <article class="overview-card">
        <dl>
          <div><dt>최근 Q&amp;A 게시일</dt><dd>${escapeHtml(latest)}</dd></div>
          <div><dt>Q&amp;A 크롤링</dt><dd>${escapeHtml(crawlText)}</dd></div>
          <div><dt>확인 시각</dt><dd>${escapeHtml(formatMinute(search.checked_at))}</dd></div>
        </dl>
      </article>
      <div class="overview-detail">${collections}</div>
    </div>
  `;
}

async function loadFreshness(refresh = false) {
  const el = document.getElementById("freshness-summary");
  const button = document.getElementById("freshness-refresh");
  button.disabled = true;
  try {
    renderFreshness(await api(`/api/admin/freshness${refresh ? "?refresh=1" : ""}`));
  } catch (error) {
    el.innerHTML = messageRow(`검색 데이터 상태를 불러오지 못했습니다. ${error.message}`, "error");
  } finally {
    button.disabled = false;
  }
}

document.getElementById("freshness-refresh").addEventListener("click", () => loadFreshness(true));

function loadOverviewTab() {
  loadAttention();
  loadAdminOverview();
  loadRevenue();
  loadFreshness();
}

// ---------------------------------------------------------------------------
// Users tab
// ---------------------------------------------------------------------------
async function loadUsers() {
  usersTbody.innerHTML = tableMessage(7, "불러오는 중입니다.");
  try {
    const data = await api(`/api/admin/users?period=${encodeURIComponent(userPeriod)}`);
    allUsers = data.users || [];
    usersError = null;
  } catch (error) {
    allUsers = [];
    usersError = error.message;
  }
  userDetails.clear();
  renderUsers();
  populateUserFilter();
}

function sortValue(user, column) {
  switch (column) {
    case "name": return (user.name || "").toLowerCase();
    case "credits": return Number(user.credits || 0);
    case "questions": return Number(user.questions || 0);
    case "cost": return Number(user.cost_usd || 0);
    case "paid": return Number(user.paid_krw || 0);
    case "last_active": return user.last_active_at || "";
    case "created": return user.created_at || "";
    default: return 0;
  }
}

function sortUsers(users) {
  if (!sortColumn) return users;
  const sorted = [...users].sort((a, b) => {
    const va = sortValue(a, sortColumn);
    const vb = sortValue(b, sortColumn);
    return va < vb ? -1 : va > vb ? 1 : 0;
  });
  if (sortDirection === "desc") sorted.reverse();
  return sorted;
}

function updateSortIcons() {
  document.querySelectorAll(".users-table th.sortable").forEach((th) => {
    const icon = th.querySelector(".sort-icon");
    const active = th.dataset.sort === sortColumn;
    icon.textContent = active ? (sortDirection === "asc" ? " ▲" : " ▼") : "";
    th.classList.toggle("sorted", active);
    if (active) th.setAttribute("aria-sort", sortDirection === "asc" ? "ascending" : "descending");
    else th.removeAttribute("aria-sort");
  });
}

function filteredUsers() {
  const q = userSearch.value.trim().toLowerCase();
  const filter = userFilter.value;
  return allUsers.filter((u) => {
    if (q && !(u.name || "").toLowerCase().includes(q) && !(u.email || "").toLowerCase().includes(q)) return false;
    if (filter === "low") return Number(u.credits) <= lowCreditThreshold;
    if (filter === "buyers") return Number(u.paid_krw) > 0;
    if (filter === "errors") return Number(u.errors) > 0;
    return true;
  });
}

function userRow(u) {
  const pic = u.picture
    ? `<img src="${escapeAttr(u.picture)}" class="user-picture" alt="" referrerpolicy="no-referrer">`
    : "";
  const low = Number(u.credits) <= lowCreditThreshold ? " low" : "";
  const open = openUserId === u.id;
  const errors = u.errors ? `<span class="cell-sub is-error">오류 ${formatNumber(u.errors)}회</span>` : "";
  const paid = u.paid_krw
    ? `${formatKrw(u.paid_krw)}<span class="cell-sub">${formatNumber(u.orders)}건</span>`
    : "—";
  return `<tr data-user-id="${u.id}">
    <td><button class="user-conversation-link" type="button" data-open-conversations="${u.id}" aria-label="${escapeAttr(u.name)} 사용자의 대화 기록 보기">${pic}<span class="user-identity"><span>${escapeHtml(u.name)}</span><span class="user-email">${escapeHtml(u.email)}</span></span></button></td>
    <td>
      <div class="credit-cell">
        <span class="balance">
          <span class="credit-badge${low}">${formatCredits(u.credits)}</span>
          <span class="cell-sub">무료 ${formatNumber(u.free_credits)} · 구매 ${formatNumber(u.paid_credits)}</span>
        </span>
        <button class="credit-adjust-btn" type="button" data-user-detail="${u.id}" aria-expanded="${open}"${open ? ` aria-controls="user-detail-${u.id}"` : ""}>상세</button>
      </div>
    </td>
    <td>${formatNumber(u.questions)}회${errors}</td>
    <td title="${escapeAttr(formatTokens(u.input_tokens, u.output_tokens, u.thinking_tokens))}">${formatCost(u.cost_usd)}</td>
    <td>${paid}</td>
    <td class="last-active-cell" title="${escapeAttr(u.last_active_at ? formatLocal(u.last_active_at) : "")}">${u.last_active_at ? formatRelative(u.last_active_at) : "—"}</td>
    <td>${formatDate(u.created_at)}</td>
  </tr>${open ? detailRow(u) : ""}`;
}

function renderUsers() {
  updateSortIcons();
  document.querySelectorAll(".period-label").forEach((label) => {
    label.textContent = label.dataset.template.replace("{period}", PERIOD_LABEL[userPeriod]);
  });
  if (usersError) {
    usersTbody.innerHTML = tableMessage(7, `사용자 목록을 불러오지 못했습니다. ${usersError}`, true);
    return;
  }
  if (!allUsers.length) {
    usersTbody.innerHTML = tableMessage(7, "가입한 사용자가 없습니다.");
    return;
  }
  const users = sortUsers(filteredUsers());
  if (!users.length) {
    usersTbody.innerHTML = tableMessage(7, "검색 결과가 없습니다.");
    return;
  }
  usersTbody.innerHTML = users.map(userRow).join("");
  if (openUserId !== null) {
    const detail = userDetails.get(openUserId);
    const container = document.querySelector(`#user-detail-${openUserId} .user-detail`);
    if (container && detail) fillUserDetail(container, openUserId, detail);
  }
}

usersTbody.addEventListener("click", (event) => {
  const conversation = event.target.closest("[data-open-conversations]");
  if (conversation) {
    openUserConversations(Number(conversation.dataset.openConversations));
    return;
  }
  const detail = event.target.closest("[data-user-detail]");
  if (detail) toggleUserDetail(Number(detail.dataset.userDetail));
});

userSearch.addEventListener("input", renderUsers);
userFilter.addEventListener("change", renderUsers);

document.querySelectorAll("[data-user-period]").forEach((button) => {
  button.addEventListener("click", () => {
    userPeriod = button.dataset.userPeriod;
    document.querySelectorAll("[data-user-period]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.userPeriod === userPeriod));
    });
    loadUsers();
  });
});

document.querySelectorAll(".users-table th.sortable").forEach((th) => {
  th.addEventListener("click", () => {
    const col = th.dataset.sort;
    if (sortColumn === col) {
      sortDirection = sortDirection === "asc" ? "desc" : "asc";
    } else {
      sortColumn = col;
      sortDirection = col === "name" ? "asc" : "desc";
    }
    renderUsers();
  });
});

function detailRow(u) {
  return `<tr class="user-detail-row" id="user-detail-${u.id}"><td colspan="7"><div class="user-detail">불러오는 중입니다.</div></td></tr>`;
}

async function toggleUserDetail(userId) {
  openUserId = openUserId === userId ? null : userId;
  renderUsers();
  if (openUserId !== null) await refreshUserDetail(userId);
}

async function refreshUserDetail(userId, status) {
  const find = () => document.querySelector(`#user-detail-${userId} .user-detail`);
  try {
    const detail = await api(`/api/admin/users/${userId}/detail`);
    userDetails.set(userId, detail);
    const user = allUsers.find((u) => u.id === userId);
    if (user && detail.user) {
      user.credits = detail.user.credits;
      user.paid_credits = detail.user.paid_credits;
      user.free_credits = detail.user.free_credits;
    }
    if (openUserId !== userId) return;
    renderUsers();
    if (status) setFormStatus(find()?.querySelector(".grant-form .form-status"), status.kind, status.text);
  } catch (error) {
    const container = find();
    if (container) container.innerHTML = `<p class="overview-error">사용자 정보를 불러오지 못했습니다. ${escapeHtml(error.message)}</p>`;
  }
}

function fillUserDetail(container, userId, detail) {
  const u = allUsers.find((user) => user.id === userId) || detail.user;
  const period = PERIOD_LABEL[userPeriod];
  const lots = (detail.lots || []).map((lot) => `<li>
      <span>${formatCredits(lot.remaining)} 남음 / ${formatCredits(lot.quantity)}</span>
      <span class="cell-sub">만료 ${formatMinute(lot.expires_at)} · ${escapeHtml(lot.order_id || "")}</span>
    </li>`).join("") || '<li class="detail-empty">없음</li>';
  const grants = (detail.grants || []).map((grant) => {
    const state = grant.revoked_at
      ? `<span class="cell-sub">${formatCredits(grant.revoked_amount)} 회수 · ${formatMinute(grant.revoked_at)}</span>`
      : `<button type="button" class="link-btn" data-revoke="${grant.id}">회수</button>`;
    return `<li>
      <span>${formatCredits(grant.amount)} · ${escapeHtml(grant.reason)}${grant.bulk_id ? " (전체 지급)" : ""}</span>
      <span class="cell-sub">${formatMinute(grant.created_at)}</span>
      ${state}
    </li>`;
  }).join("") || '<li class="detail-empty">없음</li>';
  const usage = (u.model_usage || []).map((m) => `<li>
      <span>${escapeHtml(modelLabel(m.model))} · ${formatNumber(m.message_count)}회</span>
      <span class="cell-sub">${formatTokens(m.input_tokens, m.output_tokens, m.thinking_tokens)}${costText(tokenCost(m.model, m.input_tokens, m.output_tokens, m.thinking_tokens))}</span>
    </li>`).join("") || '<li class="detail-empty">없음</li>';
  const ledger = (detail.transactions || []).map((t) => `<li class="ledger-row">
      <span>${escapeHtml(t.memo || t.type)}<span class="cell-sub">${formatMinute(t.created_at)}</span></span>
      <span class="ledger-amount ${t.amount < 0 ? "minus" : "plus"}">${t.amount > 0 ? "+" : ""}${formatNumber(t.amount)}</span>
    </li>`).join("") || '<li class="detail-empty">없음</li>';

  container.innerHTML = `
    <section>
      <h4>요약</h4>
      <dl class="detail-dl">
        <div><dt>잔액</dt><dd>${formatCredits(u.credits)} (무료 ${formatNumber(u.free_credits)} · 구매 ${formatNumber(u.paid_credits)})</dd></div>
        <div><dt>질문 (${period})</dt><dd>${formatNumber(u.questions)}회 · 오류 ${formatNumber(u.errors)}회</dd></div>
        <div><dt>비용 (${period})</dt><dd>${formatCost(u.cost_usd)}</dd></div>
        <div><dt>누적 결제</dt><dd>${u.paid_krw ? `${formatKrw(u.paid_krw)} · ${formatNumber(u.orders)}건` : "—"}</dd></div>
        <div><dt>최근 사용</dt><dd>${u.last_active_at ? formatMinute(u.last_active_at) : "—"}</dd></div>
        <div><dt>가입일</dt><dd>${formatDate(u.created_at)}</dd></div>
      </dl>
    </section>
    <section>
      <h4>남은 구매 이용권</h4>
      <ul class="detail-list">${lots}</ul>
    </section>
    <section>
      <h4>무료 이용권 지급</h4>
      <form class="grant-form" novalidate>
        <label class="visually-hidden" for="grant-amount-${userId}">지급 수량</label>
        <input type="number" id="grant-amount-${userId}" name="amount" min="1" max="10000" step="1" placeholder="수량">
        <label class="visually-hidden" for="grant-reason-${userId}">지급 사유</label>
        <input type="text" id="grant-reason-${userId}" name="reason" maxlength="100" placeholder="사유 (이용 내역에 표시)">
        <button type="submit" class="credit-save-btn">지급</button>
        <p class="form-status" aria-live="polite"></p>
      </form>
      <ul class="detail-list">${grants}</ul>
    </section>
    <section>
      <h4>모델별 사용 (${period})</h4>
      <ul class="detail-list">${usage}</ul>
    </section>
    <section class="detail-wide">
      <h4>이용 내역 (최근 50건)</h4>
      <ul class="detail-list ledger">${ledger}</ul>
    </section>
  `;
  container.querySelector(".grant-form").addEventListener("submit", (event) => {
    event.preventDefault();
    submitGrant(userId, event.currentTarget);
  });
  container.querySelectorAll("[data-revoke]").forEach((button) => {
    button.addEventListener("click", () => revokeGrant(userId, Number(button.dataset.revoke), button));
  });
}

function setFormStatus(el, kind, text) {
  if (!el) return;
  el.textContent = text;
  el.className = `form-status${kind ? ` ${kind}` : ""}`;
}

function readGrant(amountInput, reasonInput) {
  const amount = Number(amountInput.value);
  const reason = reasonInput.value.trim();
  if (!Number.isInteger(amount) || amount < 1 || amount > 10000) return { error: "수량은 1~10000장입니다" };
  if (!reason) return { error: "사유를 입력하세요" };
  return { amount, reason };
}

async function submitGrant(userId, form) {
  const status = form.querySelector(".form-status");
  const grant = readGrant(form.elements.amount, form.elements.reason);
  if (grant.error) {
    setFormStatus(status, "invalid", grant.error);
    return;
  }
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  setFormStatus(status, "", "지급 중");
  try {
    await api(`/api/admin/users/${userId}/grants`, { json: grant });
    await refreshUserDetail(userId, { kind: "ok", text: `${formatCredits(grant.amount)} 지급했습니다` });
    loadAttention();
  } catch (error) {
    setFormStatus(status, "error", `지급 실패: ${error.message}`);
    button.disabled = false;
  }
}

async function revokeGrant(userId, grantId, button) {
  const detail = userDetails.get(userId);
  const grant = (detail?.grants || []).find((g) => g.id === grantId);
  const amount = grant ? formatCredits(grant.amount) : "지급한 이용권";
  if (!confirm(`${amount}을 회수합니다. 남은 무료 잔액까지만 빼고, 구매한 이용권은 건드리지 않습니다. 회수할까요?`)) return;
  button.disabled = true;
  try {
    const data = await api(`/api/admin/grants/${grantId}/revoke`, { json: {} });
    await refreshUserDetail(userId, { kind: "ok", text: `${formatCredits(data.revoked)} 회수했습니다` });
  } catch (error) {
    button.disabled = false;
    const status = document.querySelector(`#user-detail-${userId} .grant-form .form-status`);
    setFormStatus(status, "error", `회수 실패: ${error.message}`);
  }
}

// ---------------------------------------------------------------------------
// Conversations tab
// ---------------------------------------------------------------------------
function populateUserFilter() {
  const current = convUserSelect.value;
  convUserSelect.innerHTML = '<option value="">전체 사용자</option>' + allUsers
    .map((u) => `<option value="${u.id}">${escapeHtml(u.name)} (${escapeHtml(u.email)})</option>`)
    .join("");
  convUserSelect.value = current;
}

function openUserConversations(userId) {
  openConversation(userId, null);
}

function openConversation(userId, sessionId) {
  loadedTabs.add("conversations");
  activateAdminTab("conversations");
  convUserSelect.value = userId ? String(userId) : "";
  loadSessions(userId ? String(userId) : "", sessionId);
}

convUserSelect.addEventListener("change", () => {
  loadSessions(convUserSelect.value);
});

async function loadSessions(userId, selectSessionId = null) {
  convSessionList.innerHTML = '<div class="conv-list-empty">불러오는 중입니다.</div>';
  try {
    const url = userId ? `/api/admin/users/${userId}/sessions` : "/api/admin/sessions";
    const data = await api(url);
    renderSessionList(data.sessions || [], selectSessionId);
  } catch (error) {
    convSessionList.innerHTML = `<div class="conv-list-empty is-error">대화 목록을 불러오지 못했습니다. ${escapeHtml(error.message)}</div>`;
  }
}

function renderSessionList(sessions, selectSessionId = null) {
  convMessages.innerHTML = '<div class="conv-empty">대화를 선택하세요</div>';

  if (!sessions.length) {
    convSessionList.innerHTML = '<div class="conv-list-empty">대화 기록이 없습니다</div>';
    if (selectSessionId) loadMessages(selectSessionId);
    return;
  }

  convSessionList.innerHTML = sessions
    .map((s) => {
      const deleted = s.deleted_at ? ' <span class="session-deleted-badge">삭제됨</span>' : "";
      return `<button type="button" class="conv-session-item${s.deleted_at ? " deleted" : ""}" data-session-id="${s.id}">
        <span class="conv-session-title">${escapeHtml(s.title)}${deleted}</span>
        <span class="conv-session-meta">${escapeHtml(s.user_name || "")} &middot; ${formatLocal(s.updated_at)}</span>
      </button>`;
    })
    .join("");

  const items = convSessionList.querySelectorAll(".conv-session-item");
  const select = (el) => {
    items.forEach((item) => item.classList.toggle("active", item === el));
    loadMessages(Number(el.dataset.sessionId));
  };
  items.forEach((el) => el.addEventListener("click", () => select(el)));
  if (selectSessionId) {
    const target = [...items].find((el) => Number(el.dataset.sessionId) === Number(selectSessionId));
    if (target) {
      select(target);
      target.scrollIntoView({ block: "nearest" });
    } else {
      loadMessages(selectSessionId);
    }
  }
}

async function loadMessages(sessionId) {
  convMessages.innerHTML = '<div class="conv-empty">불러오는 중입니다.</div>';
  let messages;
  try {
    messages = (await api(`/api/admin/sessions/${sessionId}/messages`)).messages || [];
  } catch (error) {
    convMessages.innerHTML = `<div class="conv-empty is-error">메시지를 불러오지 못했습니다. ${escapeHtml(error.message)}</div>`;
    return;
  }
  if (!messages.length) {
    convMessages.innerHTML = '<div class="conv-empty">메시지가 없습니다</div>';
    return;
  }

  convMessages.innerHTML = "";
  for (const msg of messages) {
    const role = msg.role === "user" ? "user" : "assistant";
    const el = document.createElement("div");
    el.className = `admin-msg ${role}`;

    const roleEl = document.createElement("div");
    roleEl.className = "admin-msg-role";
    roleEl.textContent = role === "user" ? "사용자" : "어시스턴트";
    el.appendChild(roleEl);

    if (role === "assistant" && msg.sources) {
      try {
        const sources = JSON.parse(msg.sources);
        if (sources.length) {
          const sourcesContainer = document.createElement("div");
          sourcesContainer.className = "sources";
          renderSources(sourcesContainer, sources);
          el.appendChild(sourcesContainer);
        }
      } catch {}
    }

    const contentEl = document.createElement("div");
    contentEl.className = "admin-msg-content";
    if (role === "assistant") {
      contentEl.innerHTML = marked.parse(msg.content || "");
    } else {
      contentEl.textContent = msg.content || "";
    }
    el.appendChild(contentEl);

    const footerEl = document.createElement("div");
    footerEl.className = "admin-msg-footer";
    footerEl.innerHTML = `<span class="admin-msg-time">${formatLocal(msg.created_at)}</span>`;
    if (role === "assistant" && (msg.input_tokens || msg.output_tokens || msg.thinking_tokens)) {
      const cost = tokenCost(msg.model, msg.input_tokens, msg.output_tokens, msg.thinking_tokens);
      footerEl.innerHTML += `
        <span class="api-usage-chip small">${escapeHtml(modelLabel(msg.model))}</span>
        <span class="api-usage-chip small">${formatTokens(msg.input_tokens, msg.output_tokens, msg.thinking_tokens)}</span>
        ${cost === null ? "" : `<span class="api-cost-chip small">${formatCost(cost)}</span>`}`;
    }
    el.appendChild(footerEl);
    convMessages.appendChild(el);
  }
}

function renderSources(container, sources) {
  if (!sources.length) return;

  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "sources-toggle";
  toggle.innerHTML = `<span class="arrow">&#9654;</span> 참고 문서 ${sources.length}건`;

  const list = document.createElement("div");
  list.className = "sources-list";

  sources.forEach((s) => {
    const item = document.createElement("div");
    item.className = "source-item";
    let html = `<div class="source-header">${escapeHtml(s.source)}</div>`;
    html += `<span class="source-score">유사도: ${(s.score * 100).toFixed(1)}%</span>`;
    if (s.url) {
      html += ` <a href="${escapeAttr(s.url)}" target="_blank" rel="noopener">원문 보기</a>`;
    }
    html += `<div class="source-content">${escapeHtml(s.content)}</div>`;
    item.innerHTML = html;
    list.appendChild(item);
  });

  toggle.addEventListener("click", () => {
    toggle.classList.toggle("open");
    list.classList.toggle("open");
  });

  container.appendChild(toggle);
  container.appendChild(list);
}

// ---------------------------------------------------------------------------
// Turns tab (오류·폴백)
// ---------------------------------------------------------------------------
const TURN_PAGE = 50;
let turnOffset = 0;
const TURN_STATUS_LABEL = {
  error: "오류",
  partial_error: "부분 오류",
  success_fallback: "폴백",
  success: "성공",
  pending: "처리 중",
};
const RETRIEVAL_LABEL = { partial: "검색 일부 실패", failed: "검색 실패", pending: "검색 미완료", unknown: "검색 상태 모름" };

function turnCreditLabel(turn) {
  if (turn.credit_refunded === 1) return "오류 환불됨";
  if (turn.credit_refunded === 0) {
    return ["error", "partial_error"].includes(turn.status) ? "환불 안 됨" : "1장 사용";
  }
  return turn.status === "pending" ? "—" : "기록 없음";
}

function turnRow(turn) {
  const attempted = (turn.attempted_models || []).map(modelLabel).join(" → ");
  const retrieval = RETRIEVAL_LABEL[turn.retrieval_status]
    ? `<span class="cell-sub is-error">${RETRIEVAL_LABEL[turn.retrieval_status]}</span>`
    : "";
  const timings = [
    ["검색", turn.retrieval_ms],
    ["첫 응답", turn.first_token_ms],
    ["전체", turn.total_ms],
  ].filter(([, value]) => value !== null && value !== undefined)
    .map(([label, value]) => `${label} ${formatDuration(value)}`)
    .join(" · ") || "—";
  const message = turn.error_message
    ? `<span class="cell-sub error-message" title="${escapeAttr(turn.error_message)}">${escapeHtml(turn.error_message.slice(0, 160))}</span>`
    : "";
  const chipClass = ["error", "partial_error"].includes(turn.status) ? "error" : turn.status === "success_fallback" ? "warn" : "";
  return `<tr>
    <td data-label="시각">${formatMinute(turn.created_at)}</td>
    <td data-label="사용자">${escapeHtml(turn.user_name || "탈퇴한 사용자")}<span class="cell-sub">${escapeHtml(turn.user_email || "")}</span></td>
    <td data-label="상태"><span class="status-chip ${chipClass}">${TURN_STATUS_LABEL[turn.status] || escapeHtml(turn.status)}</span>${retrieval}</td>
    <td data-label="오류">${turn.error_code ? `<code>${escapeHtml(turn.error_code)}</code>` : "—"}${message}</td>
    <td data-label="모델">${escapeHtml(attempted || "—")}${turn.resolved_model ? `<span class="cell-sub">응답 ${escapeHtml(modelLabel(turn.resolved_model))}</span>` : ""}</td>
    <td data-label="소요 시간">${timings}</td>
    <td data-label="이용권">${turnCreditLabel(turn)}</td>
    <td><button type="button" class="link-btn" data-user="${turn.user_id ?? ""}" data-session="${turn.session_id}">대화 보기</button></td>
  </tr>`;
}

async function loadTurns(append = false) {
  const tbody = document.getElementById("turns-tbody");
  const summary = document.getElementById("turn-summary");
  const more = document.getElementById("turns-more");
  if (!append) {
    turnOffset = 0;
    tbody.innerHTML = tableMessage(8, "불러오는 중입니다.");
    summary.textContent = "";
  }
  const params = new URLSearchParams({
    status: document.getElementById("turn-status").value,
    limit: String(TURN_PAGE),
    offset: String(turnOffset),
  });
  const retrieval = document.getElementById("turn-retrieval").value;
  const from = document.getElementById("turn-date-from").value;
  const to = document.getElementById("turn-date-to").value;
  if (retrieval) params.set("retrieval", retrieval);
  if (from) params.set("date_from", from);
  if (to) params.set("date_to", to);
  more.disabled = true;
  let data;
  try {
    data = await api(`/api/admin/turns?${params}`);
  } catch (error) {
    if (append) summary.textContent = `더 불러오지 못했습니다. ${error.message}`;
    else tbody.innerHTML = tableMessage(8, `기록을 불러오지 못했습니다. ${error.message}`, true);
    more.disabled = false;
    return;
  }
  const turns = data.turns || [];
  const total = Number(data.total || 0);
  if (!append && !turns.length) {
    tbody.innerHTML = tableMessage(8, "조건에 맞는 기록이 없습니다.");
  } else {
    const html = turns.map(turnRow).join("");
    if (append) tbody.insertAdjacentHTML("beforeend", html);
    else tbody.innerHTML = html;
  }
  turnOffset += turns.length;
  summary.textContent = total ? `${formatNumber(total)}건 중 ${formatNumber(turnOffset)}건` : "";
  more.hidden = turnOffset >= total;
  more.disabled = false;
}

document.getElementById("turns-tbody").addEventListener("click", (event) => {
  const button = event.target.closest("[data-session]");
  if (!button) return;
  openConversation(button.dataset.user ? Number(button.dataset.user) : null, Number(button.dataset.session));
});
["turn-status", "turn-retrieval", "turn-date-from", "turn-date-to"].forEach((id) => {
  document.getElementById(id).addEventListener("change", () => loadTurns());
});
document.getElementById("turns-more").addEventListener("click", () => loadTurns(true));

// ---------------------------------------------------------------------------
// Payments tab
// ---------------------------------------------------------------------------
const PAYMENT_STATUS_LABEL = {
  pending: "진행 중",
  paid: "완료",
  failed: "실패",
  cancelled: "결제 취소",
  expired: "미완료",
};
const REFUND_LABEL = {
  window_passed: "결제 후 7일 지남",
  used: "구매한 이용권 사용함",
  not_paid: "—",
};
let paymentSearchTimer = null;

function refundText(payment) {
  const refund = payment.refund || {};
  if (refund.eligible) return `가능 · ${formatMinute(refund.deadline)}까지`;
  return REFUND_LABEL[refund.code] || "—";
}

function paymentDetail(p) {
  const rows = [
    ["TID", p.tid || "—"],
    ["결제수단", p.method || "—"],
    ["수량 · 단가", `${formatCredits(p.quantity)} · ${formatKrw(p.unit_price)}`],
    ["지급", p.granted === null || p.granted === undefined ? "—" : formatCredits(p.granted)],
    ["남은 구매분", p.lot_quantity ? `${formatCredits(p.lot_remaining)} / ${formatCredits(p.lot_quantity)} · 만료 ${formatMinute(p.lot_expires_at)}` : "—"],
    ["회수", p.reclaimed === null || p.reclaimed === undefined ? "—" : formatCredits(p.reclaimed)],
    ["생성", formatLocal(p.created_at) || "—"],
    ["승인", formatLocal(p.approved_at) || "—"],
    ["취소", formatLocal(p.cancelled_at) || "—"],
    ["취소 사유", p.cancel_reason || "—"],
    ["실패 사유", p.fail_reason || "—"],
  ];
  return `<dl class="detail-dl">${rows.map(([dt, dd]) => `<div><dt>${dt}</dt><dd>${escapeHtml(dd)}</dd></div>`).join("")}</dl>`;
}

function paymentRow(p, index) {
  const ungranted = p.status === "paid" && !Number(p.granted);
  const note = ungranted
    ? '<span class="cell-sub is-error">이용권 미지급</span>'
    : p.status === "cancelled" && p.reclaimed !== null && p.reclaimed !== undefined
      ? `<span class="cell-sub">${formatCredits(p.reclaimed)} 회수</span>`
      : p.status === "failed" && p.fail_reason
        ? `<span class="cell-sub">${escapeHtml(p.fail_reason)}</span>`
        : "";
  const cancel = p.status === "paid"
    ? `<button type="button" class="payment-cancel-btn" data-cancel="${escapeAttr(p.order_id)}">결제 취소</button>`
    : "";
  return `<tr>
    <td data-label="구매자">${escapeHtml(p.user_email || "탈퇴한 사용자")}</td>
    <td data-label="금액">${formatKrw(p.amount)}<span class="cell-sub">${formatCredits(p.quantity)}</span></td>
    <td data-label="상태">${escapeHtml(PAYMENT_STATUS_LABEL[p.status] || p.status)}${note}</td>
    <td data-label="일시">${formatMinute(p.approved_at || p.cancelled_at || p.created_at)}</td>
    <td data-label="주문번호" class="payment-order-cell">${escapeHtml(p.order_id)}</td>
    <td data-label="환불 규정">${escapeHtml(refundText(p))}</td>
    <td class="row-actions">
      <button type="button" class="secondary-btn" data-payment-detail="${index}" aria-expanded="false" aria-controls="payment-detail-${index}">상세</button>
      ${cancel}
    </td>
  </tr>
  <tr class="detail-row" id="payment-detail-${index}" hidden><td colspan="7">${paymentDetail(p)}</td></tr>`;
}

async function loadPayments() {
  const tbody = document.getElementById("payments-tbody");
  const q = document.getElementById("payment-search").value.trim();
  const status = document.getElementById("payment-status").value;
  tbody.innerHTML = tableMessage(7, "불러오는 중입니다.");
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (status) params.set("status", status);
  let payments;
  try {
    payments = (await api(`/api/admin/payments${params.toString() ? `?${params}` : ""}`)).payments || [];
  } catch (error) {
    tbody.innerHTML = tableMessage(7, `결제 내역을 불러오지 못했습니다. ${error.message}`, true);
    return;
  }
  if (!payments.length) {
    tbody.innerHTML = tableMessage(7, q || status ? "검색 결과가 없습니다." : "결제 내역이 없습니다.");
    return;
  }
  tbody.innerHTML = payments.map(paymentRow).join("");
}

document.getElementById("payments-tbody").addEventListener("click", (event) => {
  const detail = event.target.closest("[data-payment-detail]");
  if (detail) {
    const row = document.getElementById(`payment-detail-${detail.dataset.paymentDetail}`);
    row.hidden = !row.hidden;
    detail.setAttribute("aria-expanded", String(!row.hidden));
    return;
  }
  const cancel = event.target.closest("[data-cancel]");
  if (cancel) cancelPayment(cancel.dataset.cancel, cancel);
});

document.getElementById("payment-search").addEventListener("input", () => {
  clearTimeout(paymentSearchTimer);
  paymentSearchTimer = setTimeout(loadPayments, 300);
});
document.getElementById("payment-status").addEventListener("change", loadPayments);

async function cancelPayment(orderId, button) {
  let payment;
  try {
    payment = (await api(`/api/admin/payments/${encodeURIComponent(orderId)}`)).payment;
  } catch (error) {
    alert(`주문을 불러오지 못했습니다. ${error.message}`);
    return;
  }
  if (payment.status !== "paid") {
    alert("결제 완료 상태의 주문만 취소할 수 있습니다.");
    loadPayments();
    return;
  }
  const refund = payment.refund || {};
  const verdict = refund.eligible
    ? `환불 규정: 해당 (${formatMinute(refund.deadline)}까지)`
    : `환불 규정: 해당 안 됨 (${REFUND_LABEL[refund.code] || refund.code})`;
  const summary = [
    "결제를 전액 취소합니다. 부분 취소는 하지 않습니다.",
    `구매자: ${payment.user_email || "탈퇴한 사용자"}`,
    `금액: ${formatKrw(payment.amount)} (${formatCredits(payment.quantity)})`,
    `회수할 이용권: ${formatCredits(payment.reclaimable)}`,
    verdict,
  ].join("\n");
  if (!confirm(summary)) return;
  const reason = prompt("취소 사유를 입력하세요 (100자 이내)", "관리자 취소");
  if (reason === null || !reason.trim()) return;

  button.disabled = true;
  try {
    const data = await api(`/api/admin/payments/${encodeURIComponent(orderId)}/cancel`, {
      json: { reason: reason.trim().slice(0, 100) },
    });
    alert(`결제를 취소했습니다. 회수한 이용권 ${formatCredits(data.reclaimed ?? 0)}`);
    loadPayments();
    loadUsers();
    loadAttention();
    loadRevenue();
  } catch (error) {
    alert(`결제 취소 실패: ${error.message}`);
    button.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Models tab
// ---------------------------------------------------------------------------
async function loadModels() {
  try {
    const data = await api("/api/admin/models");
    allModels = data.models || [];
    modelCatalog = data.catalog || {};
    primaryModelKey = data.primary || null;
    modelsError = null;
  } catch (error) {
    allModels = [];
    modelsError = error.message;
  }
  renderModels();
}

function renderModels() {
  const grid = document.getElementById("models-grid");
  const description = document.getElementById("models-description");
  if (modelsError) {
    description.textContent = "";
    grid.innerHTML = messageRow(`모델 목록을 불러오지 못했습니다. ${modelsError}`, "error");
    return;
  }
  description.textContent = allModels.length
    ? `${allModels.map((m) => m.label).join(" → ")} 순서로 호출합니다. 답변이 시작된 뒤 실패하면 다음 모델로 넘어가지 않습니다. 어떤 모델이 답해도 이용권은 1장입니다.`
    : "";
  grid.innerHTML = allModels.map((m) => {
    const providerLabel = m.provider === "gemini" ? "Google Gemini" : "Anthropic";
    const providerStatus = m.provider_available
      ? '<span class="model-provider-status connected">API 키 설정됨</span>'
      : '<span class="model-provider-status disconnected">API 키 없음</span>';
    // 요청한 버전을 Google 이 다른 모델로 돌려 답하면 표시한다(예: 3.7-flash → 3.8-flash).
    const resolvedModel = m.resolved_model
      ? `<span class="model-card-resolved${m.rerouted ? " rerouted" : ""}">→ ${escapeHtml(m.resolved_model)}${m.rerouted ? " (대체됨)" : ""}</span>`
      : "";
    const roleBadge = m.role === "primary"
      ? '<span class="model-default-badge">기본</span>'
      : '<span class="model-fallback-badge">폴백</span>';
    return `<div class="model-card${m.available ? "" : " unavailable"}" data-model-id="${escapeAttr(m.id)}">
      <div class="model-card-body">
        <div class="model-card-header">
          <span class="model-card-label" id="model-label-${escapeAttr(m.id)}">${escapeHtml(m.label)}</span>
          ${roleBadge}
        </div>
        <div class="model-card-provider">
          <span class="model-card-provider-name">${providerLabel}</span>
          ${providerStatus}
          ${resolvedModel}
        </div>
        <div class="model-card-toggle">
          <label class="toggle-switch">
            <input type="checkbox" data-model-toggle="${escapeAttr(m.id)}" aria-labelledby="model-label-${escapeAttr(m.id)}" ${m.admin_enabled ? "checked" : ""} ${m.provider_available ? "" : "disabled"}>
            <span class="toggle-slider"></span>
          </label>
          <span class="toggle-label">${m.admin_enabled ? "켜짐" : "꺼짐"}</span>
        </div>
      </div>
    </div>`;
  }).join("");
  grid.querySelectorAll("[data-model-toggle]").forEach((input) => {
    input.addEventListener("change", () => toggleModel(input.dataset.modelToggle, input.checked, input));
  });
}

async function toggleModel(modelKey, enabled, input) {
  const model = allModels.find((m) => m.id === modelKey);
  if (!enabled) {
    const others = allModels.filter((m) => m.id !== modelKey && m.available);
    const label = model?.label || modelKey;
    const message = others.length
      ? `${label}을(를) 끄면 이 모델을 건너뛰고 ${others.map((m) => m.label).join(" → ")} 순서로 호출합니다. 끌까요?`
      : `${label}은(는) 지금 쓸 수 있는 마지막 답변 모델입니다. 끄면 모든 질문이 실패합니다. 정말 끌까요?`;
    if (!confirm(message)) {
      input.checked = true;
      return;
    }
  }
  input.disabled = true;
  try {
    await api(`/api/admin/models/${encodeURIComponent(modelKey)}`, { method: "PATCH", json: { enabled } });
    if (model) {
      model.admin_enabled = enabled;
      model.available = model.provider_available && enabled;
    }
    renderModels();
    loadAttention();
  } catch (error) {
    alert(`모델 변경 실패: ${error.message}`);
    loadModels();
  }
}

// ---------------------------------------------------------------------------
// Settings tab
// ---------------------------------------------------------------------------
const settingsFieldset = document.getElementById("settings-fieldset");
const settingsLoadError = document.getElementById("settings-load-error");
const settingInputs = [...document.querySelectorAll("#settings-fieldset [data-key]")];
const businessInputs = [...document.querySelectorAll("#settings-fieldset [data-business]")];
const unlimitedCheckbox = document.getElementById("setting-unlimited-credits");
let loadedSettings = null;
const inflightSaves = new Map();

function rowStatus(el, kind, text) {
  const status = el.closest(".settings-row")?.querySelector(".save-status");
  if (!status) return;
  status.textContent = text;
  status.className = `save-status${kind ? ` ${kind}` : ""}`;
}

function applyDerivedSettings(settings) {
  const threshold = parseInt(settings.low_credit_threshold, 10);
  lowCreditThreshold = Number.isNaN(threshold) ? 5 : threshold;
  const rate = parseFloat(settings.usd_krw_rate);
  usdKrwRate = rate > 0 ? rate : null;
  renderUnitPriceHint();
}

function applySettings(settings) {
  loadedSettings = { ...settings };
  settingInputs.forEach((input) => {
    input.value = settings[input.dataset.key] ?? "";
  });
  businessInputs.forEach((input) => {
    input.value = settings[input.dataset.business] ?? "";
  });
  const on = ["true", "1"].includes(String(settings.unlimited_credits).toLowerCase());
  unlimitedCheckbox.checked = on;
  document.getElementById("unlimited-label").textContent = on ? "켜짐" : "꺼짐";
  applyDerivedSettings(settings);
}

// 설정을 못 읽은 채로 저장하면 화면의 빈 값이 실제 값을 덮는다. 읽기 전에는 잠근다.
async function loadSettings() {
  try {
    const data = await api("/api/admin/settings");
    applySettings(data.settings || {});
    settingsFieldset.disabled = false;
    settingsLoadError.hidden = true;
    return true;
  } catch (error) {
    loadedSettings = null;
    settingsFieldset.disabled = true;
    settingsLoadError.hidden = false;
    settingsLoadError.querySelector("span").textContent = `설정을 불러오지 못해 저장을 막았습니다. ${error.message}`;
    return false;
  }
}

document.getElementById("settings-retry").addEventListener("click", async () => {
  if (await loadSettings()) rerenderCosts();
});

function readSetting(input) {
  const raw = input.value.trim();
  const min = Number(input.min);
  const max = Number(input.max);
  const kind = input.dataset.kind;
  if (kind === "rate" && raw === "") return { value: null };
  const value = Number(raw);
  const integer = !kind;
  if (raw === "" || !Number.isFinite(value) || value < min || value > max || (integer && !Number.isInteger(value))) {
    return { error: `${formatNumber(min)}~${formatNumber(max)} ${integer ? "정수" : "값"}를 입력하세요` };
  }
  return { value };
}

function sameAsLoaded(key, value) {
  const loaded = loadedSettings?.[key];
  if (value === null) return (loaded ?? "") === "";
  return loaded !== undefined && loaded !== "" && Number(loaded) === value;
}

async function saveSetting(input) {
  if (!loadedSettings) return false;
  const key = input.dataset.key;
  const parsed = readSetting(input);
  if (parsed.error) {
    rowStatus(input, "invalid", parsed.error);
    return false;
  }
  if (sameAsLoaded(key, parsed.value)) {
    rowStatus(input, "", "");
    return true;
  }
  const pending = inflightSaves.get(key);
  if (pending && pending.value === parsed.value) return pending.promise;
  const promise = patchSettings({ [key]: parsed.value }, input);
  inflightSaves.set(key, { value: parsed.value, promise });
  try {
    return await promise;
  } finally {
    if (inflightSaves.get(key)?.promise === promise) inflightSaves.delete(key);
  }
}

async function patchSettings(body, input, savedText = "저장됨") {
  rowStatus(input, "pending", "저장 중");
  try {
    const data = await api("/api/admin/settings", { method: "PATCH", json: body });
    loadedSettings = { ...data.settings };
    applyDerivedSettings(loadedSettings);
    rowStatus(input, "ok", savedText);
    return true;
  } catch (error) {
    rowStatus(input, "error", `저장 실패: ${error.message}`);
    return false;
  }
}

function rerenderCosts() {
  if (lastOverview) renderAdminOverview(lastOverview);
  if (lastRevenue) renderRevenue(lastRevenue);
  renderUsers();
}

settingInputs.forEach((input) => {
  input.addEventListener("change", async () => {
    if (await saveSetting(input)) {
      const key = input.dataset.key;
      if (key === "usd_krw_rate" || key === "low_credit_threshold" || key === "payment_fee_rate") {
        rerenderCosts();
        if (key === "payment_fee_rate") loadRevenue();
      }
    }
  });
});

const BUSINESS_LABEL = {
  biz_name: "상호",
  biz_owner: "대표자",
  biz_reg_no: "사업자등록번호",
  biz_mail_order_no: "통신판매업신고번호",
  biz_address: "사업장 주소",
  biz_tel: "연락처",
  biz_email: "이메일",
  biz_hosting: "호스팅 제공자",
};

businessInputs.forEach((input) => {
  input.addEventListener("change", () => {
    const key = input.dataset.business;
    const value = input.value.trim();
    if (!loadedSettings || (loadedSettings[key] ?? "") === value) return;
    patchSettings({ business: { [key]: value } }, input, `${BUSINESS_LABEL[key]} 저장됨`);
  });
});

unlimitedCheckbox.addEventListener("change", async () => {
  const on = unlimitedCheckbox.checked;
  const message = on
    ? "무제한 모드를 켜면 모든 사용자의 질문에 이용권이 차감되지 않고, 이용권 사용 내역도 남지 않습니다. 켤까요?"
    : "무제한 모드를 끄면 다음 질문부터 이용권이 다시 차감됩니다. 끌까요?";
  if (!confirm(message)) {
    unlimitedCheckbox.checked = !on;
    return;
  }
  const ok = await patchSettings({ unlimited_credits: on }, unlimitedCheckbox);
  if (!ok) unlimitedCheckbox.checked = !on;
  document.getElementById("unlimited-label").textContent = unlimitedCheckbox.checked ? "켜짐" : "꺼짐";
  loadAttention();
});

// 카드 최소 승인금액 때문에 단가가 낮으면 최소 구매 수량이 올라간다. 관리자가
// 단가만 보고 "1장부터 팔린다"고 오해하지 않도록 계산해서 같이 보여준다.
function renderUnitPriceHint() {
  const hint = document.getElementById("unit-price-hint");
  const price = parseInt(document.getElementById("setting-credit-unit-price").value, 10);
  if (isNaN(price) || price < 1) {
    hint.textContent = "이용권 1장의 판매 가격";
    return;
  }
  const minQuantity = Math.max(1, Math.ceil(1000 / price));
  hint.textContent = `카드 최소 승인금액 1,000원이라 ${minQuantity}장부터 구매 가능`;
}

document.getElementById("setting-credit-unit-price").addEventListener("input", renderUnitPriceHint);

document.getElementById("monthly-refill-btn").addEventListener("click", async () => {
  const input = document.getElementById("setting-monthly-refill-credits");
  const parsed = readSetting(input);
  if (parsed.error) {
    rowStatus(input, "invalid", parsed.error);
    return;
  }
  const credits = parsed.value;
  if (!confirm(`이용권이 ${credits}장 미만인 모든 사용자를 ${credits}장까지 즉시 지급합니다. 계속하시겠습니까?`)) return;
  if (!await saveSetting(input)) {
    alert("설정 저장에 실패해 지급하지 않았습니다.");
    return;
  }
  try {
    const data = await api("/api/admin/credits/monthly-refill", { json: {} });
    alert(`${formatNumber(data.affected_users)}명에게 총 ${formatCredits(data.total_credits)}의 이용권을 지급했습니다.`);
    loadUsers();
    loadAdminOverview();
    loadAttention();
  } catch (error) {
    alert(`즉시 지급 실패: ${error.message}`);
  }
});

document.getElementById("grant-all-btn").addEventListener("click", async () => {
  const status = document.getElementById("grant-all-status");
  const amountInput = document.getElementById("grant-all-amount");
  const reasonInput = document.getElementById("grant-all-reason");
  const grant = readGrant(amountInput, reasonInput);
  if (grant.error) {
    setFormStatus(status, "invalid", grant.error);
    return;
  }
  const who = usersError ? "탈퇴하지 않은 모든 사용자" : `탈퇴하지 않은 사용자 ${formatNumber(allUsers.length)}명`;
  if (!confirm(`${who}에게 무료 이용권을 ${formatCredits(grant.amount)}씩 지급합니다.\n사유: ${grant.reason}\n계속할까요?`)) return;
  const button = document.getElementById("grant-all-btn");
  button.disabled = true;
  setFormStatus(status, "", "지급 중");
  try {
    const data = await api("/api/admin/credits/grant-all", { json: grant });
    setFormStatus(status, "ok", `${formatNumber(data.affected_users)}명에게 ${formatCredits(grant.amount)}씩, 총 ${formatCredits(data.total_credits)} 지급했습니다`);
    amountInput.value = "";
    reasonInput.value = "";
    loadUsers();
    loadAdminOverview();
  } catch (error) {
    setFormStatus(status, "error", `지급 실패: ${error.message}`);
  } finally {
    button.disabled = false;
  }
});

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------
initTheme();
checkAdmin().then(async (ok) => {
  if (!ok) return;
  // 환율과 부족 기준을 먼저 읽어야 비용·잔액이 한 번에 맞게 그려진다.
  await Promise.all([loadSettings(), loadModels()]);
  loadOverviewTab();
  loadUsers();
});
