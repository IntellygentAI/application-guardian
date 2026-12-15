import { createServer } from "node:http";
import { deleteUser } from "./admin.js";
import { readInvoice } from "./invoices.js";
import { freshInvoices, users } from "./store.js";

const port = Number(process.argv[2] || 4317);
const invoices = freshInvoices();

function currentUser(request) {
  const cookie = request.headers.cookie || "";
  const match = cookie.match(/(?:^|;\s*)session=(\w+)/);
  return match ? users[match[1]] : undefined;
}

function page(status, title, body) {
  return { status, type: "text/html", text: `<!doctype html><title>${title}</title><h1>${title}</h1>${body}` };
}

function handle(request) {
  const url = new URL(request.url, "http://localhost");
  const user = currentUser(request);
  const invoice = url.pathname.match(/^\/invoices\/([\w-]+)$/);
  if (request.method === "GET" && invoice) {
    const result = readInvoice(invoices, user, invoice[1]);
    if (result.status !== 200) return page(result.status, "Not found", "");
    return page(200, `Invoice ${result.body.id}`, `<p id="total">${result.body.total}</p>`);
  }
  const target = url.pathname.match(/^\/admin\/users\/(\w+)$/);
  if (request.method === "DELETE" && target) {
    const accounts = { ...users };
    const result = deleteUser(accounts, user, target[1]);
    return { status: result.status, type: "text/plain", text: "" };
  }
  if (url.pathname === "/health") return { status: 200, type: "text/plain", text: "ok" };
  return page(404, "Not found", "");
}

createServer((request, response) => {
  const result = handle(request);
  response.writeHead(result.status, { "content-type": result.type });
  response.end(result.text);
}).listen(port, "127.0.0.1");
