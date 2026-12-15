import { db } from "@/lib/db";
import { requireSession } from "@/lib/session";

export async function GET(request: Request, { params }: { params: { id: string } }) {
  const session = await requireSession(request);
  const invoice = await db.invoice.findFirst({ where: { id: params.id, userId: session.userId } });
  if (!invoice) return Response.json({ error: "not found" }, { status: 404 });
  return Response.json({ id: invoice.id, total: invoice.totalCents, status: invoice.status });
}
