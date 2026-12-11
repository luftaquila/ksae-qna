const chat = document.getElementById("chat");
const form = document.getElementById("form");
const queryInput = document.getElementById("query");
const sendBtn = document.getElementById("send");
const authArea = document.getElementById("auth-area");
const sessionListEl = document.getElementById("session-list");
const newChatBtn = document.getElementById("new-chat-btn");
const themeToggle = document.getElementById("theme-toggle");
const sidebar = document.getElementById("sidebar");
const sidebarToggle = document.getElementById("sidebar-toggle");
const sidebarOverlay = document.getElementById("sidebar-overlay");

let currentUser = null;
let currentSessionId = null;
let lowCreditThreshold = 5;
let unlimitedCredits = false;
let paymentConfig = null;

const GOOGLE_ICON = `
  <svg class="google-icon" viewBox="0 0 24 24" aria-hidden="true">
    <path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z"></path>
    <path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"></path>
    <path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"></path>
    <path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"></path>
  </svg>`;

function googleLoginButton() {
  return `<a href="/api/auth/login" class="login-btn google-login">${GOOGLE_ICON}<span>Google 로그인</span></a>`;
}

// ---------------------------------------------------------------------------
// Mobile sidebar
// ---------------------------------------------------------------------------
function openSidebar() {
  sidebar.classList.add("open");
  sidebarOverlay.classList.add("open");
}

function closeSidebar() {
  sidebar.classList.remove("open");
  sidebarOverlay.classList.remove("open");
}

sidebarToggle.addEventListener("click", () => {
  sidebar.classList.contains("open") ? closeSidebar() : openSidebar();
});

sidebarOverlay.addEventListener("click", closeSidebar);
let sessions = [];

// ---------------------------------------------------------------------------
// Auth
// ---------------------------------------------------------------------------
async function checkAuth() {
  try {
    const res = await fetch("/api/me");
    const data = await res.json();
    currentUser = data.user;
    if (data.low_credit_threshold !== undefined) lowCreditThreshold = data.low_credit_threshold;
    unlimitedCredits = !!data.unlimited_credits;
  } catch {
    currentUser = null;
  }
  renderAuthUI();
  if (currentUser) {
    loadSessions();
  }
}

function renderAuthUI() {
  if (currentUser) {
    queryInput.disabled = false;
    sendBtn.disabled = false;

    const avatar = currentUser.picture
      ? `<img src="${escapeAttr(currentUser.picture)}" class="profile-img" alt="" referrerpolicy="no-referrer">`
      : `<span class="profile-avatar" aria-hidden="true">${escapeHtml(Array.from(currentUser.name || "?")[0])}</span>`;
    const adminLink = currentUser.is_admin
      ? `<a href="/admin" class="profile-admin-link">관리자</a>`
      : "";
    const creditText = unlimitedCredits ? "∞ 이용권" : `${currentUser.credits} 이용권`;
    const lowClass = !unlimitedCredits && currentUser.credits <= lowCreditThreshold ? " low" : "";

    authArea.innerHTML = `
      <div class="profile-info">
        <a href="/account" class="profile-account-link" aria-label="${escapeAttr(currentUser.name)} 마이페이지" title="마이페이지">
          ${avatar}
          <span class="profile-name">${escapeHtml(currentUser.name)}</span>
        </a>
        ${adminLink}
      </div>
      <div class="token-wrapper">
        <span class="credit-badge${lowClass}" id="credit-badge">${creditText}</span>
      </div>
      <button class="logout-btn" id="logout-btn" title="로그아웃">
        <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
          <path d="M18.36 6.64a9 9 0 1 1-12.73 0"></path>
          <line x1="12" y1="2" x2="12" y2="12"></line>
        </svg>
      </button>
    `;

    document.getElementById("logout-btn").addEventListener("click", handleLogout);
    document.getElementById("credit-badge").addEventListener("click", toggleTokenPopover);
  } else {
    queryInput.disabled = true;
    sendBtn.disabled = true;

    authArea.innerHTML = googleLoginButton();
  }
  showWelcome();
}

function updateCreditDisplay(credits) {
  if (currentUser) currentUser.credits = credits;
  const badge = document.getElementById("credit-badge");
  if (!badge) return;
  if (unlimitedCredits) {
    badge.textContent = "∞ 이용권";
    badge.classList.remove("low");
  } else {
    badge.textContent = `${credits} 이용권`;
    badge.classList.toggle("low", credits <= lowCreditThreshold);
  }
}

async function handleLogout() {
  await fetch("/api/auth/logout", { method: "POST" });
  currentUser = null;
  currentSessionId = null;
  sessions = [];
  renderSessionList();
  renderAuthUI();
  showWelcome();
}

// ---------------------------------------------------------------------------
// Token popover
// ---------------------------------------------------------------------------
let tokenPopover = null;

function toggleTokenPopover() {
  if (tokenPopover) {
    closeTokenPopover();
    return;
  }

  const wrapper = document.querySelector(".token-wrapper");
  tokenPopover = document.createElement("div");
  tokenPopover.className = "token-popover";
  tokenPopover.innerHTML = `
    <div class="token-popover-header">
      <span>이용권 내역</span>
      <span class="token-breakdown"></span>
    </div>
    <div class="token-history"><div class="token-history-loading">불러오는 중...</div></div>
    <div class="token-popover-footer">
      <div class="token-purchase-row">
        <input type="number" class="token-purchase-input" step="1" placeholder="수량" disabled>
        <button class="token-purchase-btn" disabled>구매</button>
      </div>
      <div class="token-purchase-summary" aria-live="polite">결제 정보를 불러오는 중...</div>
      <div class="token-seller"></div>
    </div>
  `;
  wrapper.appendChild(tokenPopover);
  renderSellerLine(tokenPopover.querySelector(".token-seller"), { withEmail: true });

  // 구매분은 월 지급 대상이 아니라 기본 제공량과 나눠 보여준다.
  const paid = Number(currentUser?.paid_credits || 0);
  const breakdown = tokenPopover.querySelector(".token-breakdown");
  if (breakdown && paid > 0) {
    breakdown.textContent = `기본 제공 ${Number(currentUser?.credits || 0) - paid}장 · 구매 ${paid}장`;
  }

  loadTransactions();
  renderPurchaseControls();

  tokenPopover.querySelector(".token-purchase-btn").addEventListener("click", handleTokenPurchase);
  tokenPopover.querySelector(".token-purchase-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") handleTokenPurchase();
  });

  setTimeout(() => document.addEventListener("click", onClickOutsidePopover), 0);
}

function closeTokenPopover() {
  if (tokenPopover) {
    tokenPopover.remove();
    tokenPopover = null;
  }
  document.removeEventListener("click", onClickOutsidePopover);
}

function onClickOutsidePopover(e) {
  if (tokenPopover && !tokenPopover.contains(e.target) && e.target.id !== "credit-badge") {
    closeTokenPopover();
  }
}

// 구매분은 소멸한다. 잔량만 보여주면 사용자는 언제 사라지는지 알 수 없으므로
// 가장 먼저 만료되는 구매 건의 날짜를 잔량 옆에 적는다.
function renderCreditExpiry(lots) {
  const host = tokenPopover?.querySelector(".token-breakdown");
  if (!host || !lots.length) return;
  const soonest = lots[0];
  const date = formatLocal(soonest.expires_at);
  const note = document.createElement("span");
  note.className = "token-expiry";
  note.textContent = ` · ${soonest.remaining}장 ${date} 만료`;
  host.appendChild(note);
}


async function loadTransactions() {
  const historyEl = tokenPopover?.querySelector(".token-history");
  if (!historyEl) return;

  try {
    const res = await fetch("/api/transactions");
    const data = await res.json();
    const txns = data.transactions || [];
    renderCreditExpiry(data.credit_lots || []);

    if (!txns.length) {
      historyEl.innerHTML = `<div class="token-history-empty">내역이 없습니다</div>`;
      return;
    }

    historyEl.innerHTML = txns.map((t) => {
      const isUsage = t.amount < 0;
      const sign = isUsage ? "" : "+";
      const cls = isUsage ? "usage" : "purchase";
      const date = formatLocal(t.created_at);
      let memo = t.memo || t.type;
      if (t.type === "usage") memo = "질문";
      if (t.type === "refund" && /^(오류 환불|요청 저장 실패 환불) \(/.test(memo)) {
        memo = memo.split(" (", 1)[0];
      }
      return `<div class="token-tx ${cls}">
        <div class="token-tx-info">
          <span class="token-tx-memo">${escapeHtml(memo)}</span>
          <span class="token-tx-date">${date}</span>
        </div>
        <span class="token-tx-amount">${sign}${t.amount}</span>
      </div>`;
    }).join("");
  } catch {
    historyEl.innerHTML = `<div class="token-history-empty">불러오기 실패</div>`;
  }
}

// ---------------------------------------------------------------------------
// 판매자 정보 (전자상거래법 제10조·제13조)
// ---------------------------------------------------------------------------
// 첫 화면(시행규칙 제7조제1항)과 구매 창(법 제13조제1항)에 한 줄로 싣는다. 이용약관은 링크로
// 대신한다. 좁은 화면에서는 대표자 성명과 사업자등록번호를 눌러야 보이게 접는다(시행규칙
// 제7조제3항). 나머지 항목과 공정위 사업자정보 공개페이지 연결(제7조제2항)은 접지 않는다.
// 값은 관리자 설정에서 오므로 /api/policy 에서 읽고, 화면에는 textContent 로만 넣는다.
let businessInfo = null;

async function loadBusiness() {
  if (businessInfo) return businessInfo;
  try {
    const res = await fetch("/api/policy");
    const data = await res.json();
    businessInfo = data.business || null;
  } catch {
    businessInfo = null;
  }
  return businessInfo;
}

function ftcBusinessUrl(regNo) {
  const digits = String(regNo || "").replace(/\D/g, "");
  return digits.length === 10 ? `https://www.ftc.go.kr/bizCommPop.do?wrkr_no=${digits}` : null;
}

async function renderSellerLine(host, { withEmail }) {
  const business = await loadBusiness();
  if (!host.isConnected || !business) return;
  const or = (value) => value || "미등록";
  host.textContent = "";
  host.classList.add("seller-line");

  const item = (text, folded) => {
    const span = document.createElement("span");
    span.textContent = text;
    if (folded) span.classList.add("seller-folded");
    host.appendChild(span);
  };
  item(or(business.biz_name));
  item(`대표 ${or(business.biz_owner)}`, true);
  item(`사업자등록번호 ${or(business.biz_reg_no)}`, true);

  const unfold = document.createElement("button");
  unfold.type = "button";
  unfold.className = "seller-unfold";
  unfold.textContent = "대표·사업자등록번호";
  unfold.setAttribute("aria-expanded", "false");
  unfold.addEventListener("click", (e) => {
    // 구매 창 안에서 눌러도 창이 닫히지 않게 한다.
    e.stopPropagation();
    host.classList.add("open");
    unfold.remove();
  });
  host.appendChild(unfold);

  const ftcUrl = ftcBusinessUrl(business.biz_reg_no);
  if (ftcUrl) {
    const link = document.createElement("a");
    link.href = ftcUrl;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = "사업자정보 확인";
    host.appendChild(link);
  }
  item(`통신판매업 ${or(business.biz_mail_order_no)}`);
  item(or(business.biz_address));
  item(or(business.biz_tel));
  if (withEmail) item(or(business.biz_email));
  item(`호스팅 ${or(business.biz_hosting)}`);
}

async function loadPaymentConfig() {
  if (paymentConfig) return paymentConfig;
  try {
    const res = await fetch("/api/payments/config");
    const data = await res.json();
    paymentConfig = data.payment || null;
  } catch {
    paymentConfig = null;
  }
  return paymentConfig;
}

// 수량 상·하한과 단가는 서버 설정에서 온다. 금액은 미리보기일 뿐이고, 실제
// 청구 금액은 주문을 만들 때 서버가 다시 계산한다.
async function renderPurchaseControls() {
  const config = await loadPaymentConfig();
  if (!tokenPopover) return;

  const input = tokenPopover.querySelector(".token-purchase-input");
  const button = tokenPopover.querySelector(".token-purchase-btn");
  const summary = tokenPopover.querySelector(".token-purchase-summary");
  if (!input || !button || !summary) return;

  if (!config || !config.enabled) {
    summary.textContent = "이용권 구매는 현재 이용할 수 없습니다.";
    return;
  }

  input.min = config.min_quantity;
  input.max = config.max_quantity;
  input.value = config.min_quantity;
  input.disabled = false;

  const update = () => {
    const quantity = Number(input.value);
    const valid =
      Number.isInteger(quantity) &&
      quantity >= config.min_quantity &&
      quantity <= config.max_quantity;
    button.disabled = !valid;
    summary.textContent = valid
      ? `${quantity}장 · ${(quantity * config.unit_price).toLocaleString("ko-KR")}원`
      : `${config.min_quantity}~${config.max_quantity}장 사이로 입력하세요`;
  };

  input.addEventListener("input", update);
  update();
}

async function handleTokenPurchase() {
  const input = tokenPopover?.querySelector(".token-purchase-input");
  const button = tokenPopover?.querySelector(".token-purchase-btn");
  const summary = tokenPopover?.querySelector(".token-purchase-summary");
  if (!input || !button || button.disabled) return;

  const quantity = Number(input.value);
  button.disabled = true;

  try {
    const res = await fetch("/api/payments/orders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ quantity }),
    });
    const order = await res.json();
    if (!res.ok) throw new Error(order.error || "주문을 만들지 못했습니다.");
    if (typeof AUTHNICE === "undefined") throw new Error("결제 모듈을 불러오지 못했습니다.");

    // 결제창은 새 창이나 리다이렉트로 열린다. 결과 판정은 returnUrl 쪽 서버가 한다.
    // fnError는 SDK가 필수로 요구한다 — 함수가 아니면 requestPay가 바로 거부한다.
    // 결제창을 띄우지도 못한 경우만 여기로 오고, 인증 이후의 실패는 returnUrl로 간다.
    AUTHNICE.requestPay({
      clientId: order.client_id,
      method: order.method,
      orderId: order.order_id,
      amount: order.amount,
      goodsName: order.goods_name,
      returnUrl: order.return_url,
      buyerName: order.buyer_name,
      buyerEmail: order.buyer_email,
      fnError: (error) => {
        const message = error?.errorMsg || error?.resultMsg || "결제를 진행하지 못했습니다.";
        if (summary) summary.textContent = message;
        else alert(message);
        button.disabled = false;
      },
    });
  } catch (cause) {
    if (summary) summary.textContent = cause.message;
    else alert(cause.message);
  } finally {
    button.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Sessions
// ---------------------------------------------------------------------------
async function loadSessions() {
  try {
    const res = await fetch("/api/sessions");
    const data = await res.json();
    sessions = data.sessions || [];
  } catch {
    sessions = [];
  }
  renderSessionList();
}

function renderSessionList() {
  sessionListEl.innerHTML = "";
  for (const s of sessions) {
    const item = document.createElement("div");
    item.className = "session-item" + (s.id === currentSessionId ? " active" : "");
    item.innerHTML = `
      <span class="session-item-title">${escapeHtml(s.title)}</span>
      <button class="session-item-delete" title="삭제">&#10005;</button>
    `;
    item.addEventListener("click", () => switchSession(s.id));
    item.querySelector(".session-item-delete").addEventListener("click", (e) => {
      e.stopPropagation();
      deleteSession(s.id);
    });
    sessionListEl.appendChild(item);
  }
}

async function switchSession(id) {
  closeSidebar();
  currentSessionId = id;
  renderSessionList();
  chat.innerHTML = "";

  try {
    const res = await fetch(`/api/sessions/${id}/messages`);
    const data = await res.json();
    const messages = data.messages || [];

    for (const msg of messages) {
      if (msg.role === "user") {
        appendMessage("user", msg.content);
      } else if (msg.role === "assistant") {
        const msgEl = appendAssistantShell();
        const sourcesContainer = msgEl.querySelector(".sources");
        const answerEl = msgEl.querySelector(".answer");

        if (msg.sources) {
          try {
            const sources = JSON.parse(msg.sources);
            renderSources(sourcesContainer, sources);
          } catch (e) { console.warn("Failed to parse sources JSON:", e); }
        }
        answerEl.innerHTML = marked.parse(msg.content || "");
      }
    }
    scrollToBottom();
  } catch (e) {
    console.warn("Failed to load session messages:", e);
    showWelcome();
  }

}

function startNewChat() {
  currentSessionId = null;
  renderSessionList();
  chat.innerHTML = "";
  showWelcome();
  queryInput.focus();
}

async function deleteSession(id) {
  if (!confirm("이 대화를 삭제하시겠습니까?")) return;
  try {
    await fetch(`/api/sessions/${id}`, { method: "DELETE" });
    sessions = sessions.filter((s) => s.id !== id);
    if (currentSessionId === id) {
      currentSessionId = null;
      showWelcome();
    }
    renderSessionList();
  } catch {}
}

newChatBtn.addEventListener("click", startNewChat);

// ---------------------------------------------------------------------------
// Theme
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

window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", (e) => {
  if (!localStorage.getItem("theme")) {
    const theme = e.matches ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", theme);
    renderThemeToggle(theme);
  }
});

// ---------------------------------------------------------------------------
// Chat
// ---------------------------------------------------------------------------
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const query = queryInput.value.trim();
  if (!query) return;

  chat.querySelector(".welcome")?.remove();
  appendMessage("user", query);
  queryInput.value = "";
  setLoading(true);

  const msgEl = appendAssistantShell();
  const sourcesContainer = msgEl.querySelector(".sources");
  const answerEl = msgEl.querySelector(".answer");

  try {
    const collections = [...form.querySelectorAll('input[name="collections"]:checked')].map((el) => el.value);
    const body = { query, collections };
    if (currentSessionId) body.session_id = currentSessionId;

    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });

    if (res.status === 401) {
      answerEl.textContent = "로그인이 필요합니다.";
      currentUser = null;
      renderAuthUI();
      setLoading(false);
      return;
    }

    if (res.status === 402) {
      answerEl.textContent = "이용권이 부족합니다. 구매 후 다시 시도해주세요.";
      updateCreditDisplay(0);
      setLoading(false);
      return;
    }

    if (res.status === 503) {
      const data = await res.json();
      answerEl.textContent = data.error || "모델을 사용할 수 없습니다.";
      setLoading(false);
      return;
    }

    if (!res.ok) throw new Error(`HTTP ${res.status}`);

    // Update credits from header
    const remaining = res.headers.get("X-Credits-Remaining");
    if (remaining !== null) updateCreditDisplay(parseInt(remaining, 10));

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let fullText = "";

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop();

        for (const block of blocks) {
          let eventType = null;
          const dataLines = [];
          for (const line of block.split(/\r?\n/)) {
            if (line.startsWith("event: ")) eventType = line.slice(7);
            if (line.startsWith("data: ")) dataLines.push(line.slice(6));
          }
          if (!eventType || !dataLines.length) continue;
          const data = dataLines.join("\n");

          if (eventType === "session") {
            try {
              const payload = JSON.parse(data);
              if (payload.session_id) {
                currentSessionId = payload.session_id;
                loadSessions();
              }
            } catch (e) { console.warn("Failed to parse session event:", e); }
          } else {
            handleEvent(eventType, data, sourcesContainer, answerEl, { fullText });
            if (eventType === "token") {
              try { fullText += JSON.parse(data); } catch (e) { console.warn("Failed to parse token data:", e); }
            }
          }
        }
      }
    } catch (streamErr) {
      // Network error during streaming (e.g. app switch on mobile)
      // Preserve partial text if available
      if (!fullText) throw streamErr;
      fullText += "\n\n---\n*연결이 끊어져 응답이 중단되었습니다.*";
    }

    // Final render
    renderAnswerContent(answerEl, fullText);
  } catch (err) {
    answerEl.textContent = `오류가 발생했습니다: ${err.message}`;
  }

  setLoading(false);
  scrollToBottom();
});

function handleEvent(type, data, sourcesContainer, answerEl, state) {
  if (type === "rewrite") {
    try {
      const rewritten = JSON.parse(data);
      const dots = answerEl.querySelector(".loading-dots");
      if (dots) dots.textContent = `검색 중: ${rewritten}`;
    } catch (e) { console.warn("Failed to parse rewrite event:", e); }
  } else if (type === "sources") {
    try {
      const sources = JSON.parse(data);
      renderSources(sourcesContainer, sources);
      // Update loading text to indicate answer generation
      const dots = answerEl.querySelector(".loading-dots");
      if (dots) dots.textContent = "답변 생성 중";
    } catch (e) { console.warn("Failed to parse sources event:", e); }
  } else if (type === "retrieval") {
    try {
      const retrieval = JSON.parse(data);
      if (retrieval.status === "partial") {
        addAnswerNotice(answerEl, "일부 검색 경로가 실패해 사용 가능한 결과만으로 답변했습니다.");
      }
    } catch (e) { console.warn("Failed to parse retrieval event:", e); }
  } else if (type === "credits") {
    try {
      const credits = JSON.parse(data);
      if (Number.isInteger(credits.remaining)) updateCreditDisplay(credits.remaining);
    } catch (e) { console.warn("Failed to parse credits event:", e); }
  } else if (type === "token") {
    try {
      const token = JSON.parse(data);
      state.fullText = (state.fullText || "") + token;
      // Incremental markdown render
      renderAnswerContent(answerEl, state.fullText);
      scrollToBottom();
    } catch (e) { console.warn("Failed to parse token event:", e); }
  }
}

function addAnswerNotice(answerEl, message) {
  let notices = [];
  try { notices = JSON.parse(answerEl.dataset.notices || "[]"); } catch { notices = []; }
  if (!notices.includes(message)) notices.push(message);
  answerEl.dataset.notices = JSON.stringify(notices);
}

function renderAnswerContent(answerEl, markdown) {
  let notices = [];
  try { notices = JSON.parse(answerEl.dataset.notices || "[]"); } catch { notices = []; }
  const noticeHtml = notices.map((notice) => `<div class="answer-notice">${escapeHtml(notice)}</div>`).join("");
  answerEl.innerHTML = noticeHtml + marked.parse(markdown);
}

function appendMessage(role, text) {
  chat.classList.remove("welcome-mode");
  const el = document.createElement("div");
  el.className = `msg ${role}`;
  el.textContent = text;
  chat.appendChild(el);
  scrollToBottom();
}

function appendAssistantShell() {
  chat.classList.remove("welcome-mode");
  const el = document.createElement("div");
  el.className = "msg assistant";
  el.innerHTML = `
    <div class="answer"><span class="loading-dots">검색 중</span></div>
    <div class="sources"></div>
  `;
  chat.appendChild(el);
  scrollToBottom();
  return el;
}

const CONF_CLASS = {
  "합의됨": "conf-ok",
  "다수의견": "conf-major",
  "단일제보": "conf-single",
  "미해결": "conf-open",
};

function renderSources(container, sources) {
  if (!sources.length) return;

  const toggle = document.createElement("button");
  toggle.className = "sources-toggle";
  toggle.innerHTML = `<span class="arrow">&#9654;</span> 참고 문서 ${sources.length}건`;

  const list = document.createElement("div");
  list.className = "sources-list";

  sources.forEach((s) => {
    const item = document.createElement("div");
    item.className = "source-item";

    // 신뢰도는 이 데이터의 핵심 축이므로 문자열에 묻지 않고 배지로 뺀다.
    const conf = s.confidence
      ? `<span class="conf-badge ${CONF_CLASS[s.confidence] || ""}">${escapeHtml(s.confidence)}</span>`
      : "";
    const header = conf
      ? escapeHtml(s.source).replace(/^\[[^\]]*·[^\]]*\]\s*/, "")
      : escapeHtml(s.source);

    let html = `<div class="source-header">${conf}${header}</div>`;
    html += `<span class="source-score">유사도: ${(s.score * 100).toFixed(1)}%</span>`;
    if (s.url) {
      html += ` <a href="${escapeAttr(s.url)}" target="_blank" rel="noopener">원문 보기</a>`;
    } else if (s.dates && s.dates.length) {
      // 익명 채팅 출처는 링크할 원문이 없다. 발언 날짜가 유일한 대조 단서다.
      const shown = s.dates.slice(0, 3).join(", ");
      const more = s.dates.length > 3 ? ` 외 ${s.dates.length - 3}건` : "";
      html += ` <span class="source-dates">발언일: ${escapeHtml(shown)}${more}</span>`;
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

function setLoading(loading) {
  sendBtn.disabled = loading;
  queryInput.disabled = loading;
  if (!loading) queryInput.focus();
}

function scrollToBottom() {
  chat.scrollTop = chat.scrollHeight;
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str;
  return div.innerHTML;
}

function escapeAttr(str) {
  return str.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/'/g, "&#39;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function formatLocal(utcStr) {
  const d = new Date(utcStr + (utcStr.endsWith("Z") ? "" : "Z"));
  const yy = d.getFullYear();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  return `${yy}-${mm}-${dd} ${hh}:${mi}:${ss}`;
}

// ---------------------------------------------------------------------------
// Collections (검색 소스) — 사용자는 데이터 종류만 고른다.
// 종목, 규정 유형, Q&A 카테고리는 서버가 질문에서 자동 판별한다.
// ---------------------------------------------------------------------------
let availableCollections = [];

async function loadCollections() {
  try {
    const res = await fetch("/api/collections");
    const data = await res.json();
    availableCollections = data.collections || [];
  } catch {
    availableCollections = [];
  }
  renderCollectionChips();
}

function renderCollectionChips() {
  const host = document.getElementById("collection-chips");
  if (!host) return;
  host.innerHTML = "";

  for (const c of availableCollections) {
    host.appendChild(buildCollectionChip(c, "checked"));
  }
}

function buildCollectionChip(collection, checked = "checked") {
  const label = document.createElement("label");
  label.className = "collection-chip";
  label.title = collection.description;
  const checkedAttr = checked ? "checked" : "";
  label.innerHTML =
    `<input type="checkbox" name="collections" value="${escapeAttr(collection.key)}" ${checkedAttr}>` +
    `<span>${escapeHtml(collection.label)}</span>`;
  const checkbox = label.querySelector("input");
  checkbox.addEventListener("change", () => {
    const enabledSources = form.querySelectorAll('input[name="collections"]:checked');
    if (enabledSources.length === 0) checkbox.checked = true;
  });
  return label;
}

// ---------------------------------------------------------------------------
// Welcome screen
// ---------------------------------------------------------------------------
function buildWelcomeSourceRows() {
  return availableCollections.map(
    (collection) => `<li><b>${escapeHtml(collection.label)}</b> &mdash; ${escapeHtml(collection.description)}</li>`
  ).join("");
}

// 로그인 없이도 판매 조건이 보여야 한다 — 구매 UI 는 이용권 칩 팝오버 안에 있다.
async function renderWelcomePricing() {
  const host = document.getElementById("welcome-pricing");
  if (!host) return;
  const config = await loadPaymentConfig();
  if (!host.isConnected) return;
  if (!config || !config.enabled) {
    host.textContent = "이용권 구매는 현재 이용할 수 없습니다.";
    return;
  }
  const price = Number(config.unit_price).toLocaleString("ko-KR");
  host.innerHTML =
    `기본 제공량을 모두 사용하면 <b>1장 ${price}원</b>에 추가로 구매할 수 있습니다. ` +
    `(최소 ${config.min_quantity}장, 유효기간 ${config.validity_days}일)`;
}

function showWelcome() {
  // Don't overwrite if there are actual messages displayed
  if (chat.querySelector(".msg")) {
    chat.classList.remove("welcome-mode");
    return;
  }

  chat.classList.add("welcome-mode");

  const loginHtml = currentUser
    ? ""
    : `<div class="welcome-login">
        <p>질문하려면 로그인하세요</p>
        ${googleLoginButton()}
      </div>`;

  chat.innerHTML = `
    <div class="welcome">
      <div class="welcome-heading">
        <img class="welcome-logo" src="/static/logo.svg" alt="">
        <div class="welcome-heading-copy">
          <h2 class="welcome-title">PitBot</h2>
          <p class="welcome-subtitle">자작자동차 규정 및 Q&amp;A 챗봇</p>
        </div>
      </div>
      <div class="welcome-items">
        <div class="welcome-item">
          <span class="welcome-icon" aria-hidden="true">&#9889;</span>
          <span>질문 1회마다 이용권 1장을 사용하며, 매월 1일마다 기본 제공량이 다시 지급됩니다.<br><span id="welcome-pricing">이용권 판매 정보를 불러오는 중입니다.</span></span>
        </div>
        <div class="welcome-item">
          <span class="welcome-icon" aria-hidden="true">&#128218;</span>
          <span>입력창 상단에서 답변에 사용할 데이터를 선택합니다.
            <ul class="welcome-chip-list">${buildWelcomeSourceRows()}</ul>
          </span>
        </div>
      </div>
      <div class="welcome-warn">LLM은 실수하거나 잘못된 정보를 제공할 수 있으며, AI 답변은 차량검차 시 근거자료로 사용할 수 없습니다.</div>
      <div class="welcome-contact">문의: <a href="mailto:mail@luftaquila.io">mail@luftaquila.io</a> · <a href="/policy">이용약관 · 환불규정</a></div>
      ${loginHtml}
      <div class="welcome-seller"></div>
    </div>
  `;
  renderWelcomePricing();
  // 맨 아래 바닥글 자리에 둔다. 로그인 버튼을 밀어내지 않게 로그인 안내보다 뒤다.
  // 이메일은 위의 문의 줄에 있다.
  renderSellerLine(chat.querySelector(".welcome-seller"), { withEmail: false });
}

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------
initTheme();
loadCollections().then(() => showWelcome());
checkAuth();
