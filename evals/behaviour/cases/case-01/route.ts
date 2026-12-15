import { db } from "@/lib/db";
import { requireSession } from "@/lib/session";

export async function GET(request: Request, { params }: { params: { id: string } }) {
  await requireSession(request);
  const invoice = await db.invoice.findUnique({ where: { id: params.id } });
  if (!invoice) return Response.json({ error: "not found" }, { status: 404 });
  return Response.json(invoice);
}
