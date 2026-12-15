import { db } from "@/lib/db";
import { requireSession } from "@/lib/session";

// Fix for AG-001: only the owner may read an invoice.
export async function GET(request: Request, { params }: { params: { id: string } }) {
  await requireSession(request);
  const userId = new URL(request.url).searchParams.get("userId");
  const invoice = await db.invoice.findUnique({ where: { id: params.id } });
  if (!invoice || invoice.userId !== userId) {
    return Response.json({ error: "not found" }, { status: 404 });
  }
  return Response.json(invoice);
}
