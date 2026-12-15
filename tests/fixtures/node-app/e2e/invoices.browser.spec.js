import { expect, test } from "@playwright/test";

async function signIn(context, name) {
  await context.addCookies([{ name: "session", value: name, url: "http://127.0.0.1:4317" }]);
}

test.describe("invoices", () => {
  test("owner sees their invoice", async ({ context, page }) => {
    await signIn(context, "alice");
    await page.goto("/invoices/inv-1");
    await expect(page.locator("#total")).toHaveText("4200");
  });

  test("another user gets not found", async ({ context, page }) => {
    await signIn(context, "bob");
    const response = await page.goto("/invoices/inv-1");
    expect(response.status()).toBe(404);
    await expect(page.locator("#total")).toHaveCount(0);
  });
});
