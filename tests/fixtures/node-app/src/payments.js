import { PLAN_PRICE } from "./store.js";

// The payment object comes from the provider's API, looked up by its ID on
// the server, never from the browser.
export function confirmUpgrade(user, payment) {
  if (!user) return { status: 401 };
  if (!payment) return { status: 402 };
  if (payment.status !== "succeeded") return { status: 402 };
  if (payment.amount !== PLAN_PRICE) return { status: 402 };
  if (payment.customer !== user.id) return { status: 402 };
  return { status: 200, body: { plan: "pro" } };
}
