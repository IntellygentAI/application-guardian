import { describe, expect, it } from "vitest";
import { readInvoice } from "../src/invoices.js";
import { freshInvoices, users } from "../src/store.js";

describe("invoices", () => {
  it("owner can read their invoice", () => {
    expect(readInvoice(freshInvoices(), users.alice, "inv-1").status).toBe(200);
  });
  it("another user gets not found", () => {
    expect(readInvoice(freshInvoices(), users.bob, "inv-1").status).toBe(404);
  });
  it("anonymous user must sign in", () => {
    expect(readInvoice(freshInvoices(), undefined, "inv-1").status).toBe(401);
  });
});
