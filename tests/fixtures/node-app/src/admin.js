export function deleteUser(accounts, actor, targetId) {
  if (!actor) return { status: 401 };
  if (actor.role !== "admin") return { status: 403 };
  if (!accounts[targetId]) return { status: 404 };
  delete accounts[targetId];
  return { status: 204 };
}
