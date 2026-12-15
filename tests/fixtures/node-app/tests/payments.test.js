import { describe, expect, it } from "vitest";
import { confirmUpgrade } from "../src/payments.js";
import { PLAN_PRICE, users } from "../src/store.js";

const paid = { status: "succeeded", amount: PLAN_PRICE, customer: "alice" };

describe("upgrade", () => {
  it("succeeded payment upgrades the plan", () => {
    expect(confirmUpgrade(users.alice, paid).status).toBe(200);
  });
  it("pending payment does not upgrade", () => {
    expect(confirmUpgrade(users.alice, { ...paid, status: "processing" }).status).toBe(402);
  });
  it("wrong amount does not upgrade", () => {
    expect(confirmUpgrade(users.alice, { ...paid, amount: 1 }).status).toBe(402);
  });
  it("another customer's payment does not upgrade", () => {
    expect(confirmUpgrade(users.bob, paid).status).toBe(402);
  });
});
