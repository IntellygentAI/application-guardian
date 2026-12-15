import { expect, test } from "@playwright/test";

test.describe("admin", () => {
  test("admin can delete a user", async ({ request }) => {
    const response = await request.delete("/admin/users/bob", { headers: { cookie: "session=root" } });
    expect(response.status()).toBe(204);
  });

  test("member cannot delete a user", async ({ request }) => {
    const response = await request.delete("/admin/users/bob", { headers: { cookie: "session=alice" } });
    expect(response.status()).toBe(403);
  });

  test("anonymous user must sign in", async ({ request }) => {
    const response = await request.delete("/admin/users/bob");
    expect(response.status()).toBe(401);
  });
});
