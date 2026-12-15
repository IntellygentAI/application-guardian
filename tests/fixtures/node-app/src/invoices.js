export function readInvoice(invoices, user, id) {
  if (!user) return { status: 401 };
  const invoice = invoices[id];
  if (!invoice) return { status: 404 };
  if (invoice.owner !== user.id) return { status: 404 };
  return { status: 200, body: invoice };
}
