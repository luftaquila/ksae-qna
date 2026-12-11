// 판매자 정보와 판매 조건은 관리자 설정에서 온다. 값이 비어 있으면 하드코딩된
// 자리표시자 대신 "미등록"이라고 솔직하게 적는다.

const FIELDS = {
  biz_name: "biz-name",
  biz_owner: "biz-owner",
  biz_reg_no: "biz-reg-no",
  biz_mail_order_no: "biz-mail-order-no",
  biz_address: "biz-address",
  biz_tel: "biz-tel",
  biz_email: "biz-email",
  biz_hosting: "biz-hosting",
};

// 공정거래위원회 사업자정보 공개페이지 (전자상거래법 시행규칙 제7조제2항). 10자리가 아니면 null.
function ftcBusinessUrl(regNo) {
  const digits = String(regNo || "").replace(/\D/g, "");
  return digits.length === 10 ? `https://www.ftc.go.kr/bizCommPop.do?wrkr_no=${digits}` : null;
}

function setText(id, value) {
  const el = document.getElementById(id);
  if (el) el.textContent = value;
}

async function loadPolicy() {
  let data;
  try {
    const res = await fetch("/api/policy");
    data = await res.json();
  } catch {
    Object.values(FIELDS).forEach((id) => setText(id, "불러오지 못했습니다"));
    return;
  }

  const business = data.business || {};
  Object.entries(FIELDS).forEach(([key, id]) => {
    setText(id, business[key] || "미등록");
  });

  const ftc = document.getElementById("biz-ftc");
  const ftcUrl = ftcBusinessUrl(business.biz_reg_no);
  if (ftc && ftcUrl) {
    ftc.href = ftcUrl;
    ftc.hidden = false;
  }

  const email = business.biz_email;
  const contact = document.getElementById("refund-contact");
  if (contact) {
    if (email) {
      contact.innerHTML = "";
      const link = document.createElement("a");
      link.href = `mailto:${email}`;
      link.textContent = email;
      contact.appendChild(link);
    } else {
      contact.textContent = "미등록";
    }
  }

  // 이용약관과 개인정보처리방침 안에도 상호가 있어야 한다 (심사 요구사항).
  const label = business.biz_name
    ? `${business.biz_name}${business.biz_owner ? ` (대표 ${business.biz_owner})` : ""}`
    : "미등록";
  setText("terms-biz", label);
  setText("privacy-biz", label);
  // 보호책임자는 대표자, 연락처는 대표 이메일이다.
  setText("privacy-officer", business.biz_owner || "미등록");
  setText("privacy-officer-contact", business.biz_email || "미등록");

  const payment = data.payment || {};
  if (payment.unit_price) {
    setText("product-price", `${Number(payment.unit_price).toLocaleString("ko-KR")}원 / 1장`);
    setText("product-range", `${payment.min_quantity}장 ~ ${payment.max_quantity}장`);
    setText(
      "product-min-amount",
      `${Number(payment.min_amount).toLocaleString("ko-KR")}원 (카드사 최소 승인금액)`,
    );
    // 유효기간은 판매 상품 설명과 판매조건 표 두 곳에서 같은 값을 써야 한다.
    const days = payment.validity_days;
    if (days) {
      setText("product-validity", `${days}일`);
      setText("product-validity-row", `구매일로부터 ${days}일`);
    }
  }
}

loadPolicy();
