import type { Announcement, ClientMessage, ClientTicket, HomeResponse } from "./types";

// Contract S3 examples, with synthetic content for methods without an example.
const ticket: ClientTicket = {
  id: "00000004-0000-4000-8000-000000000001", ticketNumber: 1042,
  status: "in_progress", level: "l1", cycle: 1, assigned: true,
  canRate: false, canReopen: false, createdAt: "2026-12-19T10:00:00Z",
};
const welcome = { text: "👋 Привет", entities: [{ type: "bold" as const, offset: 3, length: 6 }] };
const message: ClientMessage = {
  ...welcome, id: "00000005-0000-4000-8000-000000000001", ticketId: ticket.id,
  seq: 1, sender: "operator", attachments: [], createdAt: "2026-12-19T10:00:20Z",
};
const closed: ClientTicket = { ...ticket, id: "00000004-0000-4000-8000-000000000002", ticketNumber: 1041, status: "closed", assigned: false, canRate: true, canReopen: true };
const home: HomeResponse = { companyName: "Тестовая поддержка", welcome, active: ticket, lastClosed: closed, pendingRatingId: closed.id };
const newsCursor = "example+/=next";
const news: Announcement[] = [
  { id: "00000008-0000-4000-8000-000000000001", body: { text: "Добро пожаловать! Здесь будут публиковаться новости поддержки.", entities: [] }, publishedAt: "2026-12-19T10:00:20Z" },
  { id: "00000008-0000-4000-8000-000000000002", body: { text: "Обращения можно продолжить в чате с ботом.", entities: [] }, publishedAt: "2026-12-18T10:00:00Z" },
];

// Only used when local examples were explicitly enabled in the dev server.
const exampleScenario = import.meta.env.VITE_MINIAPP_EXAMPLE_SCENARIO;

export const exampleFetch: typeof fetch = async (input, init) => {
  init?.signal?.throwIfAborted();
  const url = new URL(String(input), "https://example.invalid");
  const path = url.pathname.replace(/^\/api\/miniapp\/v1/, "");
  const method = init?.method ?? "GET";
  if (path === "/session" && method === "POST") {
    return Response.json({ accessToken: "local-example-token", expiresAt: new Date(Date.now() + 3_600_000).toISOString() });
  }
  if ((path === "/home" && exampleScenario === "home-error") ||
      ((path === "/faq" || path === "/announcements") && exampleScenario === "help-error")) {
    return Response.json({ error: { code: "SERVICE_UNAVAILABLE", message: "Service unavailable", details: null, request_id: new Headers(init?.headers).get("X-Request-Id") } }, { status: 503, headers: { "Retry-After": "4" } });
  }
  if (path === "/home") {
    return Response.json(exampleScenario === "empty"
      ? { ...home, active: null, lastClosed: null, pendingRatingId: null }
      : exampleScenario === "no-ticket" ? { ...home, active: null } : home);
  }
  if (path === "/faq") return Response.json(exampleScenario === "empty" ? [] : [{ id: "00000007-0000-4000-8000-000000000001", question: "Как связаться с поддержкой?", answer: { text: "Откройте активное обращение или создайте новое.", entities: [] } }]);
  if (path === "/announcements") {
    if (exampleScenario === "empty") return Response.json({ items: [], nextCursor: null });
    return Response.json(url.searchParams.get("cursor") === newsCursor
      ? { items: [news[1]], nextCursor: null }
      : { items: [news[0]], nextCursor: newsCursor });
  }
  if (path === "/tickets" && method === "POST") return Response.json({ ...ticket, status: "new", assigned: false }, { status: 201 });
  if (/^\/tickets\/[^/]+$/.test(path)) return Response.json({ ...ticket, id: path.split("/")[2] });
  if (path.endsWith("/messages")) {
    const id = path.split("/")[2];
    if (method === "GET") return Response.json({ ticket: { ...ticket, id }, items: [{ ...message, ticketId: id }], hasOlder: false, hasNewer: false });
    const data = init?.body instanceof FormData ? Object.fromEntries(init.body) : JSON.parse(String(init?.body));
    return Response.json({ ...message, id: crypto.randomUUID(), ticketId: id, sender: "client", seq: 2, text: data.text ?? "", entities: [] }, { status: 201 });
  }
  if (path.endsWith("/rating")) return Response.json({ score: JSON.parse(String(init?.body)).score, ratedAt: new Date().toISOString() }, { status: 201 });
  if (path.endsWith("/reopen")) return Response.json({ ...ticket, id: path.split("/")[2], cycle: JSON.parse(String(init?.body)).cycle + 1, status: "new", assigned: false });
  if (path.endsWith("/file")) return new Response("Пример файла", { headers: { "Content-Type": "application/octet-stream", "Content-Disposition": 'attachment; filename="example.txt"' } });
  return Response.json({ error: { code: "NOT_FOUND", message: "Not found", details: null, request_id: new Headers(init?.headers).get("X-Request-Id") } }, { status: 404 });
};
