import { test, expect, Page } from "@playwright/test";

test.describe("Admin Console", () => {
  const mockSettings = {
    status: "success",
    settings: {
      enable_places_fallback: {
        key: "enable_places_fallback",
        value: false,
        type: "bool",
        category: "sourcing",
        description: "Enable Layer 3 commercial discovery via Google Places.",
      },
      relevance_min_confidence: {
        key: "relevance_min_confidence",
        value: 80,
        type: "int",
        category: "relevance",
        description: "Minimum semantic relevance score required for leads.",
        min: 50,
        max: 99,
      },
    },
  };

  async function complete2FALogin(page: Page, inSpanish = false) {
    await page.fill("#admin-email-input", "ops@chiketto.co");
    await page.fill("#admin-api-key-input", "valid-secret-key");
    await page.click(inSpanish ? "button:has-text('Enviar Código 2FA')" : "button:has-text('Send 2FA Code')");
    await expect(page.locator("#admin-otp-input")).toBeVisible();
    await page.fill("#admin-otp-input", "654321");
    await page.click(inSpanish ? "button:has-text('Verificar e Ingresar')" : "button:has-text('Verify & Sign In')");
  }

  test.beforeEach(async ({ page }) => {
    let isLoggedIn = false;
    let operatorEmail = "";

    await page.addInitScript(() => {
      localStorage.setItem("michito_lang", "en_US");
    });

    await page.route("**/api/v1/fx/trm", (route) =>
      route.fulfill({ status: 200, body: JSON.stringify({ trm_usd: 4000, trm_dop: 70 }) })
    );

    await page.route("**/api/v1/admin/auth/session", async (route) => {
      if (isLoggedIn) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            status: "success",
            authenticated: true,
            operator_email: operatorEmail,
            expires_at: "2026-12-22T01:00:00Z",
          }),
        });
      } else {
        await route.fulfill({
          status: 401,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Unauthorized" }),
        });
      }
    });

    await page.route("**/api/v1/admin/auth/request-otp", async (route) => {
      const body = route.request().postDataJSON();
      if (body?.email === "ops@chiketto.co" && body?.passphrase === "valid-secret-key") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            status: "otp_sent",
            challenge_id: "otp_test_123",
            masked_email: "op***@chiketto.co",
            expires_in_seconds: 300,
            delivery_channel: "dev_console",
          }),
        });
      } else {
        await route.fulfill({
          status: 401,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Invalid credentials or unauthorized operator." }),
        });
      }
    });

    await page.route("**/api/v1/admin/auth/verify-otp", async (route) => {
      const body = route.request().postDataJSON();
      if (body?.challenge_id === "otp_test_123" && body?.code === "654321") {
        isLoggedIn = true;
        operatorEmail = body.email;
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            status: "success",
            authenticated: true,
            operator_email: operatorEmail,
            expires_at: "2026-12-22T01:00:00Z",
          }),
        });
      } else {
        await route.fulfill({
          status: 401,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Invalid verification code." }),
        });
      }
    });

    await page.route("**/api/v1/admin/auth/logout", async (route) => {
      isLoggedIn = false;
      operatorEmail = "";
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ status: "success", authenticated: false }),
      });
    });

    await page.route("**/api/v1/admin/settings", async (route) => {
      if (!isLoggedIn) {
        await route.fulfill({ status: 401, body: JSON.stringify({ detail: "Unauthorized" }) });
        return;
      }
      if (route.request().method() === "GET") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(mockSettings),
        });
      } else {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ status: "success", settings: mockSettings.settings }),
        });
      }
    });

    await page.route("**/api/v1/admin/orders*", async (route) => {
      const url = new URL(route.request().url());
      const reqPage = Number(url.searchParams.get("page") || "1");
      const reqSize = Number(url.searchParams.get("page_size") || "20");
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "success",
          count: 1,
          summary: {
            total_orders: 25,
            paid_orders: 18,
            pending_hitl_orders: 3,
            failed_orders: 1,
            total_gross_revenue_cop: 1000000,
            total_estimated_cost_cop: 50000,
            total_net_margin_cop: 950000,
            avg_yield_pct: 90,
          },
          pagination: {
            page: reqPage,
            page_size: reqSize,
            total_items: 25,
            total_pages: 2,
          },
          analytics: {
            by_status: [
              { status: "completed", count: 18, gross_revenue_cop: 850000 },
              { status: "pending_hitl_review", count: 3, gross_revenue_cop: 150000 },
            ],
            by_country: [
              { country: "CO", orders: 20, avg_yield_pct: 92, gross_revenue_cop: 800000, net_margin_cop: 760000 },
              { country: "DO", orders: 5, avg_yield_pct: 80, gross_revenue_cop: 200000, net_margin_cop: 190000 },
            ],
            daily_series: [
              { date: "2026-12-10", orders: 10, gross_revenue_cop: 400000, estimated_cost_cop: 20000, net_margin_cop: 380000 },
              { date: "2026-12-11", orders: 15, gross_revenue_cop: 600000, estimated_cost_cop: 30000, net_margin_cop: 570000 },
            ],
          },
          orders: [
            {
              order_id: reqPage === 2 ? "order_page2" : "order_123",
              status: "pending_hitl",
              payment_status: "pending",
              client_name: "Test Client",
              client_email: reqPage === 2 ? "page2@example.com" : "test@example.com",
              country: "CO",
              city: "Medellín",
              campaign_id: "camp_1",
              tier: 2,
              currency: "COP",
              directionality: "vendor_to_clients",
              requested_leads: 100,
              verified_yield: 90,
              yield_pct: 90,
              gross_revenue_cop: 1000000,
              estimated_api_cost_cop: 50000,
              net_margin_cop: 950000,
              net_margin_pct: 95,
              created_at: "2024-10-01T12:00:00Z",
              prompt: "Empresas activas en Medellín",
            },
          ],
        }),
      });
    });

    await page.route("**/api/v1/admin/hitl**", async (route) => {
      if (route.request().url().includes("/resolve")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ status: "success" }),
        });
        return;
      }
      const url = new URL(route.request().url());
      const reqPage = Number(url.searchParams.get("page") || "1");
      const reqSize = Number(url.searchParams.get("page_size") || "10");
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "success",
          count: 1,
          pagination: {
            page: reqPage,
            page_size: reqSize,
            total_items: 14,
            total_pages: 2,
          },
          analytics: {
            total_reviews: 18,
            by_status: { open: 14, resolved: 3, dismissed: 1 },
            by_trigger: [
              { trigger: "borderline_leads", count: 9 },
              { trigger: "zero_yield", count: 5 },
            ],
          },
          items: [
            {
              review_id: reqPage === 2 ? "review_page2" : "review_abc",
              order_id: "order_123",
              country: "CO",
              city: "Medellín",
              triggers: ["borderline_leads"],
              status: "open",
              requested_limit: 100,
              delivered_count: 90,
              evaluated_count: 120,
              rejected_count: 30,
              created_at: "2024-10-01T12:05:00Z",
              summary_payload: { some_data: true },
            },
          ],
        }),
      });
    });

    await page.route("**/api/v1/admin/enrichment**", async (route) => {
      if (route.request().url().includes("/action")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ status: "success", result: { company_id: "CO_900111222" } }),
        });
        return;
      }
      const url = new URL(route.request().url());
      const reqPage = Number(url.searchParams.get("page") || "1");
      const reqSize = Number(url.searchParams.get("page_size") || "20");
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "success",
          count: 1,
          summary: {
            total_companies: 242000,
            enriched_total: 12450,
            enriched_pct: 5.1,
            pending_total: 210000,
            no_website_confirmed_total: 15000,
            exhausted_90d_total: 4550,
            with_website_total: 9200,
            p0_queue_pending: 420,
            enriched_last_24h: 250,
            enriched_last_7d: 1750,
          },
          pagination: {
            page: reqPage,
            page_size: reqSize,
            total_items: 40,
            total_pages: 2,
          },
          analytics: {
            by_country: [
              { country: "CO", total: 140000, enriched: 8000, pending: 120000, no_website_confirmed: 9000, exhausted_90d: 3000, with_website: 6200 },
              { country: "DO", total: 102000, enriched: 4450, pending: 90000, no_website_confirmed: 6000, exhausted_90d: 1550, with_website: 3000 },
            ],
            by_source: [
              { source: "cross_registry", count: 7800 },
              { source: "dns_probe", count: 4650 },
            ],
          },
          companies: [
            {
              company_id: reqPage === 2 ? "DO_131555666" : "CO_900111222",
              tax_id: reqPage === 2 ? "131555666" : "900111222",
              country: reqPage === 2 ? "DO" : "CO",
              legal_name: reqPage === 2 ? "LOCKERS CARIBE SRL" : "ACME LOGISTICA SAS",
              trade_name: "",
              municipality: reqPage === 2 ? "Santo Domingo" : "Medellín",
              primary_ciiu: "4923",
              website_url: "https://acmelogistica.com.co",
              website_status: "ONLINE_ACTIVE_HTTP200",
              business_summary: "Transporte y logística corporativa en Medellín",
              semantic_confidence: 94,
              enrichment_priority: 100,
              enrichment_status: "enriched",
              enrichment_source: "dns_probe",
              enriched_at: "2026-12-21T08:00:00Z",
              email_count: 1,
              phone_count: 1,
              channels: [
                {
                  channel_id: "ch_email_1",
                  channel_type: "email",
                  raw_value: "ventas@acmelogistica.com.co",
                  verification_state: "smtp_deliverable",
                  mx_host: "aspmx.l.google.com",
                  suppressed_opt_out: false,
                  usage: "sales_inbox",
                },
              ],
            },
          ],
        }),
      });
    });

    await page.goto("/admin");
  });

  test("should block invalid credentials and invalid 2FA OTP codes", async ({ page }) => {
    await expect(page.locator("h2").filter({ hasText: "Operator Access" })).toBeVisible();

    // Invalid passphrase
    await page.fill("#admin-email-input", "ops@chiketto.co");
    await page.fill("#admin-api-key-input", "wrong-key");
    await page.click("button:has-text('Send 2FA Code')");
    await expect(page.locator(".admin-error")).toContainText("Invalid credentials");

    // Valid step 1 -> wrong OTP code in step 2
    await page.fill("#admin-api-key-input", "valid-secret-key");
    await page.click("button:has-text('Send 2FA Code')");
    await expect(page.locator("[data-testid='dev-otp-notice']")).toBeVisible();

    await page.fill("#admin-otp-input", "000000");
    await page.click("button:has-text('Verify & Sign In')");
    await expect(page.locator(".admin-error")).toBeVisible();
  });

  test("should authenticate via 2FA without storing secrets in sessionStorage and navigate all 4 tabs", async ({ page }) => {
    await complete2FALogin(page);

    await expect(page.locator("h2").filter({ hasText: "Admin Console" })).toBeVisible();
    await expect(page.locator("[data-testid='admin-operator-chip']")).toContainText("ops@chiketto.co");

    // Verify zero secret is stored in browser sessionStorage
    const storedKey = await page.evaluate(() => sessionStorage.getItem("michito_admin_api_key"));
    expect(storedKey).toBeNull();

    // Orders & Margin tab
    await expect(page.locator(".admin-tab.active")).toContainText("Orders & Margin");
    await expect(page.locator(".admin-kpi-card").filter({ hasText: "Total Orders" })).toBeVisible();
    await expect(page.locator("td").filter({ hasText: "test@example.com" })).toBeVisible();

    // HITL Queue tab
    await page.click("button:has-text('HITL Queue')");
    await expect(page.locator(".admin-hitl-card h5")).toContainText("review_abc");

    // Enrichment Auditor tab
    await page.click("button:has-text('Enrichment')");
    await expect(page.locator("[data-testid='enrichment-charts-grid']")).toBeVisible();
    await expect(page.locator("td").filter({ hasText: "ACME LOGISTICA SAS" })).toBeVisible();

    // Live Controls tab
    await page.click("button:has-text('Live Controls')");
    await expect(page.locator("h3").filter({ hasText: "Safety Kill-Switches & API Caps" })).toBeVisible();
    await expect(page.locator(".admin-setting-key").filter({ hasText: "enable_places_fallback" })).toBeVisible();
  });

  test("should inspect enrichment company details, trigger QA actions, and paginate", async ({ page }) => {
    await complete2FALogin(page);
    await page.click("button:has-text('Enrichment')");

    await expect(page.locator("[data-testid='admin-pagination']")).toContainText("Showing 1–20 of 40");

    // Expand company QA drawer
    await page.locator("tr.admin-order-row .admin-row-expand-btn").first().click();
    const detail = page.locator("[data-testid='enrichment-detail-CO_900111222']");
    await expect(detail).toBeVisible();
    await expect(detail).toContainText("ventas@acmelogistica.com.co");

    // Trigger Reject Bad Domain QA action
    await detail.locator("button:has-text('Reject Bad Domain')").click();
    await expect(page.locator(".admin-inline-toast")).toContainText("QA action applied");

    // Navigate to page 2
    await page.locator("[data-testid='admin-pagination'] button:has-text('Next')").click();
    await expect(page.locator("td").filter({ hasText: "LOCKERS CARIBE SRL" })).toBeVisible();
  });

  test("should toggle settings and save", async ({ page }) => {
    await complete2FALogin(page);
    await page.click("button:has-text('Live Controls')");

    const toggle = page.locator(".admin-kill-switches .admin-toggle input");
    await expect(toggle).not.toBeChecked();
    await page.locator(".admin-kill-switches .admin-slider").click();
    await expect(toggle).toBeChecked();

    await page.locator("input[type='number']").fill("85");
    await page.click("button:has-text('Save Settings')");
    await expect(page.locator(".admin-success-msg")).toContainText("Saved!");
  });

  test("should sign out cleanly and clear session", async ({ page }) => {
    await complete2FALogin(page);
    await expect(page.locator("h2").filter({ hasText: "Admin Console" })).toBeVisible();

    await page.click("button:has-text('Sign Out')");
    await expect(page.locator("h2").filter({ hasText: "Operator Access" })).toBeVisible();
  });

  test("should render standalone shell, switch ES/EN across all tabs, and stay responsive on mobile", async ({ page }) => {
    await expect(page.locator(".navbar-container")).toHaveCount(0);
    await expect(page.locator("footer")).toHaveCount(0);

    // Switch EN -> ES on login gate
    await page.click("[data-testid='admin-lang-toggle']");
    await expect(page.locator("h2").filter({ hasText: "Acceso de Operador" })).toBeVisible();

    await complete2FALogin(page, true);
    await expect(page.locator("h2").filter({ hasText: "Consola de Administración" })).toBeVisible();
    await expect(page.locator("th").filter({ hasText: "ID Pedido" })).toBeVisible();

    // Enrichment tab in Spanish
    await page.click("button:has-text('Enriquecimiento')");
    await expect(page.locator("h4").filter({ hasText: "Cobertura de Enriquecimiento por País" })).toBeVisible();
    await expect(page.locator("th").filter({ hasText: "Empresa / ID Fiscal" })).toBeVisible();

    // Mobile viewport overflow check
    await page.setViewportSize({ width: 390, height: 844 });
    const hasOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2);
    expect(hasOverflow).toBe(false);
  });
});
