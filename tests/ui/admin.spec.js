import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { adminModels, installAdminMocks, setThemeBeforeLoad } from "./mocks.js";

const viewports = [
  { name: "desktop", width: 1440, height: 1000 },
  { name: "tablet", width: 1024, height: 768 },
  { name: "mobile", width: 390, height: 844 },
];

const TABS = ["운영 현황", "사용자", "대화 기록", "오류·폴백", "결제", "모델", "설정"];

async function openAdmin(page, options) {
  await installAdminMocks(page, options);
  await page.goto("/static/admin.html");
}

for (const viewport of viewports) {
  for (const theme of ["light", "dark"]) {
    test(`admin visual · ${viewport.name} · ${theme}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await setThemeBeforeLoad(page, theme);
      await openAdmin(page);
      await page.waitForFunction(() => document.fonts.status === "loaded");
      await expect(page.getByRole("tab", { name: "운영 현황" })).toHaveAttribute("aria-selected", "true");
      await expect(page).toHaveScreenshot(`admin-${viewport.name}-${theme}.png`, { animations: "disabled" });
    });
  }
}

test("admin navigation and model controls work without health-check copy", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await setThemeBeforeLoad(page, "light");
  await openAdmin(page);
  await page.waitForFunction(() => document.fonts.status === "loaded");
  await page.getByRole("tab", { name: "모델" }).click();
  await expect(page.locator(".model-card")).toHaveCount(3);
  await expect(page.locator("#tab-models")).toContainText("Gemini 3.7 Flash → Gemini 3.6 Flash → Gemini 3.5 Flash 순서로 호출합니다.");
  await expect(page.locator("#tab-models")).not.toContainText("Gemini Pro");
  await expect(page.locator("#models-grid")).toContainText("API 키 설정됨");
  await expect(page.locator("#models-grid")).toContainText("기본");
  await expect(page.locator("#models-grid")).toContainText("폴백");
  await expect(page.locator("#models-grid")).not.toContainText("차감 이용권");
  await expect(page.locator("#models-grid")).not.toContainText(/Canary|상태 확인|최근 요청 실패/);
  await expect(page).toHaveScreenshot("admin-desktop-models-light.png", { animations: "disabled" });
  await page.getByRole("tab", { name: "대화 기록" }).click();
  await page.locator(".conv-session-item").first().click();
  await expect(page.locator(".admin-msg")).toHaveCount(2);
  await expect(page.locator(".admin-msg-footer").last()).toContainText("Gemini 3.6 Flash");
  await expect(page.locator(".admin-msg-footer").last()).toContainText("입력 100 · 출력 30 · 추론 12");
  await expect(page).toHaveScreenshot("admin-desktop-conversation-light.png", { animations: "disabled" });
});

test("admin overview exposes actionable period metrics", async ({ page }) => {
  await openAdmin(page);

  const summary = page.locator("#usage-summary");
  await expect(summary).toContainText("답변 안정성");
  await expect(summary).toContainText("98.4%");
  await expect(summary).toContainText("검색 저하");
  await expect(summary).toContainText("1.3초");
  await expect(summary).toContainText("$0.42");
  await expect(summary).toContainText("오류 환불");
  await expect(summary).toContainText("Gemini 3.7 Flash");

  const periodRequest = page.waitForRequest((request) => {
    const url = new URL(request.url());
    return url.pathname === "/api/admin/overview" && url.searchParams.get("period") === "7d";
  });
  await page.locator("#tab-overview").getByRole("button", { name: "7일" }).click();
  await periodRequest;
  await expect(page.locator("#tab-overview").getByRole("button", { name: "7일" })).toHaveAttribute("aria-pressed", "true");
});

test("the attention list opens the matching filtered view", async ({ page }) => {
  await openAdmin(page);
  const list = page.locator("#attention-list");
  await expect(list.locator("li")).toHaveCount(3);
  await expect(list.locator("li").first()).toContainText("이용권이 지급되지 않은 주문 1건");
  await expect(list).toContainText("무제한 모드 켜짐");

  const ungranted = page.waitForRequest((request) => {
    const url = new URL(request.url());
    return url.pathname === "/api/admin/payments" && url.searchParams.get("status") === "ungranted";
  });
  await list.locator("li").first().getByRole("button", { name: "보기" }).click();
  await ungranted;
  await expect(page.getByRole("tab", { name: "결제" })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator("#payment-status")).toHaveValue("ungranted");
});

test("a clean service says there is nothing to check", async ({ page }) => {
  await openAdmin(page, { attention: [] });
  await expect(page.locator("#attention-list")).toHaveText("확인할 것이 없습니다.");
});

test("revenue and costs show dollars until an exchange rate is saved", async ({ page }) => {
  await openAdmin(page);
  const revenue = page.locator("#revenue-summary");
  await expect(revenue).toContainText("19,300원");
  await expect(revenue).toContainText("$0.42");
  await expect(revenue).toContainText("수수료 3.5%");
  await expect(revenue).toContainText("7일 안에 만료");
  await expect(revenue).not.toContainText("순매출 − 비용");
  await expect(page.locator("#freshness-summary")).toContainText("2026-08-05");
  await expect(page.locator("#freshness-summary")).toContainText("4,210개");
  await expect(page.locator("#freshness-summary")).toContainText("Q&A 크롤링없음");

  await page.getByRole("tab", { name: "설정" }).click();
  const rate = page.locator("#setting-usd-krw-rate");
  await expect(rate).toHaveValue("");
  const patch = page.waitForRequest((request) =>
    new URL(request.url()).pathname === "/api/admin/settings" && request.method() === "PATCH"
  );
  await rate.fill("1400");
  await rate.press("Enter");
  expect((await patch).postDataJSON()).toEqual({ usd_krw_rate: 1400 });
  await expect(page.locator('[data-setting="usd_krw_rate"] .save-status')).toHaveText("저장됨");

  await page.getByRole("tab", { name: "운영 현황" }).click();
  await expect(revenue).toContainText("588원");
  await expect(revenue).toContainText("순매출 − 비용");
  await expect(page.locator("#usage-summary")).toContainText("588원");
});

test("settings that failed to load cannot be saved", async ({ page }) => {
  let patched = false;
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/admin/settings" && request.method() === "PATCH") patched = true;
  });
  await openAdmin(page, { fail: ["/api/admin/settings"] });
  await page.getByRole("tab", { name: "설정" }).click();
  await expect(page.locator("#settings-load-error")).toBeVisible();
  await expect(page.locator("#settings-load-error")).toContainText("설정을 불러오지 못해 저장을 막았습니다");
  await expect(page.locator("#setting-default-credits")).toBeDisabled();
  await expect(page.locator("#setting-unlimited-credits")).toBeDisabled();
  await expect(page.locator("#monthly-refill-btn")).toBeDisabled();
  expect(patched).toBe(false);
});

test("settings save only the changed field and flag an invalid one", async ({ page }) => {
  await openAdmin(page);
  await page.getByRole("tab", { name: "설정" }).click();
  const defaults = page.locator("#setting-default-credits");
  await expect(defaults).toHaveValue("15");

  const patch = page.waitForRequest((request) =>
    new URL(request.url()).pathname === "/api/admin/settings" && request.method() === "PATCH"
  );
  await defaults.fill("30");
  await defaults.press("Enter");
  expect((await patch).postDataJSON()).toEqual({ default_credits: 30 });
  await expect(page.locator('[data-setting="default_credits"] .save-status')).toHaveText("저장됨");

  let patchedAgain = false;
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/admin/settings" && request.method() === "PATCH") patchedAgain = true;
  });
  const validity = page.locator("#setting-credit-validity-days");
  await validity.fill("120");
  await validity.press("Enter");
  await expect(page.locator('[data-setting="credit_validity_days"] .save-status')).toContainText("1~90");
  expect(patchedAgain).toBe(false);

  const business = page.waitForRequest((request) =>
    new URL(request.url()).pathname === "/api/admin/settings" && request.method() === "PATCH"
  );
  await page.locator("#setting-biz-tel").fill("010-0000-0000");
  await page.locator("#setting-biz-tel").press("Enter");
  expect((await business).postDataJSON()).toEqual({ business: { biz_tel: "010-0000-0000" } });
  await expect(page.locator('[data-setting="business"] .save-status')).toHaveText("연락처 저장됨");
});

test("unlimited mode states what it does before switching", async ({ page }) => {
  await openAdmin(page);
  await page.getByRole("tab", { name: "설정" }).click();
  let message = "";
  page.once("dialog", (dialog) => {
    message = dialog.message();
    dialog.dismiss();
  });
  await page.locator('[data-setting="unlimited_credits"] .toggle-switch').click();
  await expect.poll(() => message).toContain("이용권 사용 내역도 남지 않습니다");
  await expect(page.locator("#setting-unlimited-credits")).not.toBeChecked();
});

test("admin configures and immediately applies the monthly credit refill", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await setThemeBeforeLoad(page, "light");
  await openAdmin(page);
  page.on("dialog", (dialog) => dialog.accept());
  await page.getByRole("tab", { name: "설정" }).click();

  const input = page.locator("#setting-monthly-refill-credits");
  await expect(input).toHaveValue("20");
  await input.fill("24");

  const settingsRequest = page.waitForRequest((request) =>
    new URL(request.url()).pathname === "/api/admin/settings" && request.method() === "PATCH"
  );
  const refillRequest = page.waitForRequest((request) =>
    new URL(request.url()).pathname === "/api/admin/credits/monthly-refill" && request.method() === "POST"
  );
  await page.locator("#monthly-refill-btn").click();

  expect((await settingsRequest).postDataJSON()).toEqual({ monthly_refill_credits: 24 });
  await refillRequest;
  await expect(page).toHaveScreenshot("admin-desktop-settings-light.png", { animations: "disabled" });
});

test("bulk grant needs a reason and confirms before granting", async ({ page }) => {
  await openAdmin(page);
  await page.getByRole("tab", { name: "설정" }).click();
  await page.locator("#grant-all-amount").fill("2");
  await page.locator("#grant-all-btn").click();
  await expect(page.locator("#grant-all-status")).toHaveText("사유를 입력하세요");

  await page.locator("#grant-all-reason").fill("점검 보상");
  let message = "";
  page.once("dialog", (dialog) => {
    message = dialog.message();
    dialog.accept();
  });
  const grant = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/admin/credits/grant-all");
  await page.locator("#grant-all-btn").click();
  expect((await grant).postDataJSON()).toEqual({ amount: 2, reason: "점검 보상" });
  expect(message).toContain("사용자 2명에게 무료 이용권을 2장씩");
  await expect(page.locator("#grant-all-status")).toContainText("총 4장 지급했습니다");
});

test("clicking a user name opens only that user's conversations", async ({ page }) => {
  await openAdmin(page);
  await page.getByRole("tab", { name: "사용자" }).click();

  const filteredRequest = page.waitForRequest((request) =>
    new URL(request.url()).pathname === "/api/admin/users/1/sessions"
  );
  await page.getByRole("button", { name: "김피트 사용자의 대화 기록 보기" }).click();
  await filteredRequest;

  await expect(page.getByRole("tab", { name: "대화 기록" })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator("#conv-user-select")).toHaveValue("1");
  await expect(page.locator(".conv-session-item")).toHaveCount(1);
  await expect(page.locator(".conv-session-item")).toContainText("Formula 지상고 기준");
});

test("user rows split balances and period usage, and the detail grants and revokes", async ({ page }) => {
  await openAdmin(page);
  await page.getByRole("tab", { name: "사용자" }).click();
  const row = page.locator('tr[data-user-id="1"]');
  await expect(row).toContainText("18장");
  await expect(row).toContainText("무료 8 · 구매 10");
  await expect(row).toContainText("오류 1회");
  await expect(row).toContainText("3,000원");
  await expect(page.locator(".users-table thead")).toContainText("질문 (30일)");

  const lifetime = page.waitForRequest((request) => {
    const url = new URL(request.url());
    return url.pathname === "/api/admin/users" && url.searchParams.get("period") === "all";
  });
  await page.locator("#tab-users").getByRole("button", { name: "전체" }).click();
  await lifetime;
  await expect(page.locator(".users-table thead")).toContainText("질문 (누적)");

  await page.locator("#user-filter").selectOption("buyers");
  await expect(page.locator("tr[data-user-id]")).toHaveCount(1);
  await page.locator("#user-search").fill("없는사람");
  await expect(page.locator("#users-tbody")).toHaveText("검색 결과가 없습니다.");
  await page.locator("#user-search").fill("");
  await page.locator("#user-filter").selectOption("");

  await row.getByRole("button", { name: "상세" }).click();
  const detail = page.locator("#user-detail-1");
  await expect(detail).toContainText("10장 남음 / 30장");
  await expect(detail).toContainText("장애 보상");
  await expect(detail).toContainText("2장 회수");
  await expect(detail).toContainText("관리자 지급 · 장애 보상");

  const grant = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/admin/users/1/grants");
  await detail.getByLabel("지급 수량").fill("5");
  await detail.getByLabel("지급 사유").fill("이벤트");
  await detail.getByRole("button", { name: "지급" }).click();
  expect((await grant).postDataJSON()).toEqual({ amount: 5, reason: "이벤트" });
  await expect(page.locator("#user-detail-1 .form-status")).toHaveText("5장 지급했습니다");

  let message = "";
  page.once("dialog", (dialog) => {
    message = dialog.message();
    dialog.accept();
  });
  const revoke = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/admin/grants/5/revoke");
  await page.locator("#user-detail-1").getByRole("button", { name: "회수" }).click();
  await revoke;
  expect(message).toContain("구매한 이용권은 건드리지 않습니다");
  await expect(page.locator("#user-detail-1 .form-status")).toHaveText("3장 회수했습니다");
});

test("a failed user list is reported as an error, not as an empty list", async ({ page }) => {
  await openAdmin(page, { fail: ["/api/admin/users"] });
  await page.getByRole("tab", { name: "사용자" }).click();
  await expect(page.locator("#users-tbody")).toContainText("사용자 목록을 불러오지 못했습니다");
});

test("the error log filters turns and links to the conversation", async ({ page }) => {
  await openAdmin(page);
  const first = page.waitForRequest((request) => {
    const url = new URL(request.url());
    return url.pathname === "/api/admin/turns" && url.searchParams.get("status") === "problem";
  });
  await page.getByRole("tab", { name: "오류·폴백" }).click();
  await first;
  const rows = page.locator("#turns-tbody tr");
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText("rate_limit");
  await expect(rows.first()).toContainText("Gemini 3.7 Flash → Gemini 3.6 Flash → Gemini 3.5 Flash");
  await expect(rows.first()).toContainText("오류 환불됨");
  await expect(rows.nth(1)).toContainText("검색 일부 실패");
  await expect(rows.nth(1)).toContainText("응답 Gemini 3.6 Flash");

  const filtered = page.waitForRequest((request) => {
    const url = new URL(request.url());
    return url.pathname === "/api/admin/turns" && url.searchParams.get("status") === "success_fallback" && url.searchParams.get("retrieval") === "degraded";
  });
  await page.locator("#turn-retrieval").selectOption("degraded");
  await page.locator("#turn-status").selectOption("success_fallback");
  await filtered;
  await expect(rows).toHaveCount(1);

  await rows.first().getByRole("button", { name: "대화 보기" }).click();
  await expect(page.getByRole("tab", { name: "대화 기록" })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator(".conv-session-item.active")).toContainText("Formula 지상고 기준");
  await expect(page.locator(".admin-msg")).toHaveCount(2);
});

test("payments can be searched, opened and checked against the refund policy", async ({ page }) => {
  await openAdmin(page);
  await page.getByRole("tab", { name: "결제" }).click();
  const rows = page.locator("#payments-tbody > tr:not(.detail-row)");
  await expect(rows).toHaveCount(4);
  await expect(rows.first()).toContainText("가능 · 2026-08-13");
  await expect(rows.nth(1)).toContainText("결제 후 7일 지남");

  await rows.first().getByRole("button", { name: "상세" }).click();
  await expect(page.locator("#payment-detail-0")).toContainText("nicepay-tid-0001");
  await expect(page.locator("#payment-detail-0")).toContainText("30장 / 30장");

  let message = "";
  page.once("dialog", (dialog) => {
    message = dialog.message();
    dialog.dismiss();
  });
  await rows.first().getByRole("button", { name: "결제 취소" }).click();
  await expect.poll(() => message).toContain("회수할 이용권: 30장");
  expect(message).toContain("구매자: pit@example.com");
  expect(message).toContain("금액: 3,000원 (30장)");
  expect(message).toContain("환불 규정: 해당");
  expect(message).toContain("부분 취소는 하지 않습니다");

  const search = page.waitForRequest((request) => new URL(request.url()).searchParams.get("q") === "E5F6");
  await page.locator("#payment-search").fill("E5F6");
  await search;
  await expect(rows).toHaveCount(1);
  await page.locator("#payment-search").fill("없는주문");
  await expect(page.locator("#payments-tbody")).toHaveText("검색 결과가 없습니다.");
});

test("payments stay readable on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openAdmin(page);
  await page.getByRole("tab", { name: "결제" }).click();
  const row = page.locator("#payments-tbody > tr:not(.detail-row)").first();
  for (const text of ["3,000원", "완료", "PB20260806A1B2C3D4", "가능 · 2026-08-13"]) {
    await expect(row.getByText(text, { exact: false }).first()).toBeVisible();
  }
  const cancel = row.getByRole("button", { name: "결제 취소" });
  await expect(cancel).toBeVisible();
  const box = await cancel.boundingBox();
  expect(box.x + box.width).toBeLessThanOrEqual(390);
});

test("disabling the last available model warns that every question will fail", async ({ page }) => {
  const models = adminModels.map((model, index) => (index === 0 ? model : { ...model, admin_enabled: false, available: false }));
  await openAdmin(page, { models });
  await page.getByRole("tab", { name: "모델" }).click();
  let message = "";
  page.once("dialog", (dialog) => {
    message = dialog.message();
    dialog.dismiss();
  });
  await page.locator(".model-card").first().locator(".toggle-switch").click();
  await expect.poll(() => message).toContain("마지막 답변 모델");
  expect(message).toContain("모든 질문이 실패합니다");
  await expect(page.locator(".model-card").first().locator("input")).toBeChecked();
});

test("admin has no serious accessibility violations", async ({ page }) => {
  await openAdmin(page);
  for (const name of TABS) {
    await page.getByRole("tab", { name }).click();
    await page.waitForTimeout(100);
    if (name === "사용자") {
      await page.locator('tr[data-user-id="1"]').getByRole("button", { name: "상세" }).click();
      await expect(page.locator("#user-detail-1")).toContainText("장애 보상");
    }
    if (name === "결제") {
      await page.locator("#payments-tbody").getByRole("button", { name: "상세" }).first().click();
    }
    // 표 행 hover 배경은 기존 디자인 그대로라 마우스를 치운 상태로 본다.
    await page.mouse.move(0, 0);
    const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
    expect(results.violations.filter((violation) => ["serious", "critical"].includes(violation.impact)), name).toEqual([]);
  }
});

for (const width of [320, 375, 414, 768]) {
  test(`admin does not overflow at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await openAdmin(page);
    for (const name of TABS) {
      await page.getByRole("tab", { name }).click();
      await page.waitForTimeout(100);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow, name).toBeLessThanOrEqual(0);
    }
  });
}
