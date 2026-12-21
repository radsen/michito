import { test, expect } from "@playwright/test";

test.describe("Admin Console", () => {
  const mockSettings = {
    status: "ok",
    settings: [
      {
        key: "ENABLE_MOCK_PAYMENTS",
        value: false,
        type: "boolean",
        description: "Bypass Wompi/Stripe and mark all orders as paid immediately.",
        group: "Safety Kill-Switches"
      },
      {
        key: "MAX_LEADS_PER_ORDER",
        value: 1000,
        type: "int",
        description: "Hard limit on leads per checkout.",
        group: "Engine Limits"
      }
    ]
  };

  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem('michito_lang', 'en_US');
    });
    // Setup API mocks
    await page.route("**/api/v1/fx/trm", (route) => route.fulfill({ status: 200, body: JSON.stringify({ trm_usd: 4000, trm_dop: 70 }) }));
    await page.route("**/api/v1/admin/settings", async (route) => {
      const request = route.request();
      const apiKey = request.headers()["x-admin-api-key"];
      
      if (apiKey === "valid-secret-key") {
        if (request.method() === "GET") {
          await route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify(mockSettings),
          });
        } else if (request.method() === "PATCH") {
          await route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({ status: "ok", settings: mockSettings.settings }),
          });
        }
      } else {
        await route.fulfill({
          status: 401,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Unauthorized" }),
        });
      }
    });

    await page.goto("/admin");
  });

  test("should render the login gate and block invalid keys", async ({ page }) => {
    await expect(page.locator("h2").filter({ hasText: "Operator Access" })).toBeVisible();
    
    // Attempt login with invalid key
    await page.fill("input[type='password']", "wrong-key");
    await page.click("button:has-text('Authenticate')");

    // Should see error
    await expect(page.locator(".admin-error")).toContainText("Invalid or unauthorized API key.");
    
    // Should stay on login screen
    await expect(page.locator("h2").filter({ hasText: "Operator Access" })).toBeVisible();
  });

  test("should allow login with valid key and display settings", async ({ page }) => {
    // Login with valid key
    await page.fill("input[type='password']", "valid-secret-key");
    await page.click("button:has-text('Authenticate')");

    // Should transition to console
    await expect(page.locator("h2").filter({ hasText: "Admin Console" })).toBeVisible();
    await expect(page.locator(".admin-tab.active")).toContainText("Live Controls");

    // Settings should be grouped and visible
    await expect(page.locator("h3").filter({ hasText: "Safety Kill-Switches" })).toBeVisible();
    await expect(page.locator("h3").filter({ hasText: "Engine Limits" })).toBeVisible();

    // Check individual settings
    await expect(page.locator(".admin-setting-key").filter({ hasText: "ENABLE_MOCK_PAYMENTS" })).toBeVisible();
    await expect(page.locator(".admin-setting-key").filter({ hasText: "MAX_LEADS_PER_ORDER" })).toBeVisible();
  });

  test("should toggle settings and save", async ({ page }) => {
    await page.fill("input[type='password']", "valid-secret-key");
    await page.click("button:has-text('Authenticate')");

    await expect(page.locator("h2").filter({ hasText: "Admin Console" })).toBeVisible();

    // The mock setup returns ENABLE_MOCK_PAYMENTS as false
    const toggle = page.locator(".admin-kill-switches .admin-toggle input");
    await expect(toggle).not.toBeChecked();

    // Click the toggle (click the slider actually, but Playwright can check the input)
    await page.locator(".admin-kill-switches .admin-slider").click();
    await expect(toggle).toBeChecked();

    // Change int value
    const maxLeadsInput = page.locator("input[type='number']");
    await maxLeadsInput.fill("2000");

    // Save
    await page.click("button:has-text('Save Settings')");
    await expect(page.locator(".admin-success-msg")).toBeVisible();
    await expect(page.locator(".admin-success-msg")).toContainText("Saved!");
  });

  test("should sign out successfully", async ({ page }) => {
    await page.fill("input[type='password']", "valid-secret-key");
    await page.click("button:has-text('Authenticate')");
    await expect(page.locator("h2").filter({ hasText: "Admin Console" })).toBeVisible();

    // Click Sign Out
    await page.click("button:has-text('Sign Out')");

    // Should return to login
    await expect(page.locator("h2").filter({ hasText: "Operator Access" })).toBeVisible();

    // Key should be gone (a new attempt without filling gives validation block, 
    // or filling wrong gives error, meaning we are back at the gate)
    await page.fill("input[type='password']", "wrong-key");
    await page.click("button:has-text('Authenticate')");
    await expect(page.locator(".admin-error")).toBeVisible();
  });
});
