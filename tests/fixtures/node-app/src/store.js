// Synthetic users and records. No real data.
export const users = {
  alice: { id: "alice", role: "member" },
  bob: { id: "bob", role: "member" },
  root: { id: "root", role: "admin" },
};

export const PLAN_PRICE = 1200;

export function freshInvoices() {
  return { "inv-1": { id: "inv-1", owner: "alice", total: 4200 } };
}
