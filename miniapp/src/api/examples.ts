import type { Announcement, ClientMessage, ClientTicket, HomeResponse, RatingResponse } from "./types";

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
let closed: ClientTicket = { ...ticket, id: "00000004-0000-4000-8000-000000000002", ticketNumber: 1041, status: "closed", assigned: false, canRate: true, canReopen: true };
const home: HomeResponse = { companyName: "Тестовая поддержка", welcome, active: ticket, lastClosed: closed, pendingRatingId: closed.id };
const newsCursor = "example+/=next";
const news: Announcement[] = [
  { id: "00000008-0000-4000-8000-000000000001", body: { text: "Добро пожаловать! Здесь будут публиковаться новости поддержки.", entities: [] }, publishedAt: "2026-12-19T10:00:20Z" },
  { id: "00000008-0000-4000-8000-000000000002", body: { text: "Обращения можно продолжить в чате с ботом.", entities: [] }, publishedAt: "2026-12-18T10:00:00Z" },
];

// Only used when local examples were explicitly enabled in the dev server.
const exampleScenario = import.meta.env.VITE_MINIAPP_EXAMPLE_SCENARIO;
let active = exampleScenario === "empty" || exampleScenario === "no-ticket" ? null : ticket;
const closedId = closed.id;
let closedReopened = false;
const closedMutations = new Map<string, { payload: string; result: RatingResponse | ClientTicket; status: number }>();
const closedSnapshot = (): ClientTicket => ({ ...closed, canReopen: !active && closed.canReopen });
const creations = new Map<string, ClientTicket>();
const uploadedFiles = new Map<string, File>();
const sentMessages = new Map<string, { message: ClientMessage; payload: string }>();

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
      ? { ...home, active, lastClosed: null, pendingRatingId: null }
      : { ...home, active, lastClosed: closedReopened ? null : closedSnapshot(), pendingRatingId: !closedReopened && closed.canRate ? closed.id : null });
  }
  if (path === "/faq") return Response.json(exampleScenario === "empty" ? [] : [{ id: "00000007-0000-4000-8000-000000000001", question: "Как связаться с поддержкой?", answer: { text: "Откройте активное обращение или создайте новое.", entities: [] } }]);
  if (path === "/announcements") {
    if (exampleScenario === "empty") return Response.json({ items: [], nextCursor: null });
    return Response.json(url.searchParams.get("cursor") === newsCursor
      ? { items: [news[1]], nextCursor: null }
      : { items: [news[0]], nextCursor: newsCursor });
  }
  if (path === "/tickets" && method === "POST") {
    const headers = new Headers(init?.headers);
    const key = headers.get("Idempotency-Key")!;
    const previous = creations.get(key);
    if (previous) return Response.json(previous, { status: 201 });
    if (active) return Response.json({ error: { code: "CLIENT_ACTIVE_TICKET_EXISTS", message: "Active ticket exists", details: null, request_id: headers.get("X-Request-Id") } }, { status: 409 });
    active = { ...ticket, id: crypto.randomUUID(), status: "new", assigned: false, createdAt: new Date().toISOString() };
    creations.set(key, active);
    return Response.json(active, { status: 201 });
  }
  if (/^\/tickets\/[^/]+$/.test(path)) {
    const id = path.split("/")[2].toLowerCase();
    if (active?.id === id) return Response.json(active);
    if (exampleScenario !== "empty" && !closedReopened && closed.id === id) return Response.json(closedSnapshot());
  }
  if (path.endsWith("/messages")) {
    const id = path.split("/")[2];
    const snapshot = active?.id === id.toLowerCase() ? active : exampleScenario !== "empty" && !closedReopened && closed.id === id.toLowerCase() ? closedSnapshot() : null;
    if (!snapshot) return Response.json({ error: { code: "NOT_FOUND", message: "Not found", details: null, request_id: new Headers(init?.headers).get("X-Request-Id") } }, { status: 404 });
    const records: ClientMessage[] = snapshot.id === ticket.id && exampleScenario === "chat-history"
        ? Array.from({ length: 35 }, (_, index) => ({ ...message, id: `00000005-0000-4000-8000-${String(index + 1).padStart(12, "0")}`, seq: index * 2 + 1, sender: index % 2 ? "client" : "operator", text: `Сообщение ${index + 1}`, entities: [] }))
        : snapshot.status === "new" && snapshot.id !== closedId ? [] : [{ ...message, ticketId: snapshot.id }];
    records.push(...[...sentMessages.values()].map(sent => sent.message).filter(record => record.ticketId === snapshot.id));
    if (method === "GET") {
      const before = url.searchParams.has("before") ? Number(url.searchParams.get("before")) : null;
      const after = url.searchParams.has("after") ? Number(url.searchParams.get("after")) : null;
      const limit = Number(url.searchParams.get("limit") ?? 30);
      const matching = records.filter(record => (before === null || record.seq < before) && (after === null || record.seq > after));
      const items = after === null ? matching.slice(-limit) : matching.slice(0, limit);
      const first = items[0]?.seq ?? before ?? after ?? 0;
      const last = items.at(-1)?.seq ?? after ?? before ?? 0;
      return Response.json({ ticket: snapshot, items, hasOlder: records.some(record => record.seq < first), hasNewer: records.some(record => record.seq > last) });
    }
    const form = init?.body instanceof FormData ? init.body : null;
    const data = form ? Object.fromEntries(form) : JSON.parse(String(init?.body));
    const files = form ? form.getAll("files") as File[] : [];
    const headers = new Headers(init?.headers);
    const key = headers.get("Idempotency-Key")!;
    const fileSignatures = await Promise.all(files.map(async file => {
      const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
      return [file.name, file.type, file.size, Array.from(new Uint8Array(digest))];
    }));
    init?.signal?.throwIfAborted();
    const payload = JSON.stringify([snapshot.id, data.cycle, data.text, fileSignatures]);
    const reject = (code: string) => Response.json({ error: { code, message: code, details: null, request_id: headers.get("X-Request-Id") } }, { status: 409 });
    const previous = sentMessages.get(key);
    if (previous) return previous.payload === payload ? Response.json(previous.message, { status: 201 }) : reject("IDEMPOTENCY_MISMATCH");
    if (snapshot.status === "closed") return reject("TICKET_CLOSED");
    if (Number(data.cycle) !== snapshot.cycle) return reject("STALE_CYCLE");
    const latestSent = [...sentMessages.values()].filter(sent => sent.message.ticketId === snapshot.id).map(sent => sent.message.seq);
    const attachments = files.map(file => {
      const id = crypto.randomUUID();
      uploadedFiles.set(id, file);
      return { id, fileName: file.name, fileSizeBytes: file.size, fileType: /\.(jpe?g|png|webp)$/i.test(file.name) ? "photo" as const : "document" as const, mimeType: file.type || "application/octet-stream" };
    });
    const result: ClientMessage = { ...message, attachments, id: crypto.randomUUID(), ticketId: snapshot.id, sender: "client", seq: Math.max(0, ...records.map(record => record.seq), ...latestSent) + 1, text: data.text ?? "", entities: [], createdAt: new Date().toISOString() };
    sentMessages.set(key, { message: result, payload });
    if (active?.id === snapshot.id && active.status === "waiting_client") active = { ...active, status: "in_progress" };
    return Response.json(result, { status: 201 });
  }
  if (method === "POST" && (path.endsWith("/rating") || path.endsWith("/reopen"))) {
    const id = path.split("/")[2].toLowerCase();
    const headers = new Headers(init?.headers);
    const key = headers.get("Idempotency-Key")!;
    const data = JSON.parse(String(init?.body));
    const payload = JSON.stringify([path, data.cycle, data.score]);
    const reject = (code: string, status = 409) => Response.json({ error: { code, message: code, details: null, request_id: headers.get("X-Request-Id") } }, { status });
    const previous = closedMutations.get(key);
    if (previous) return previous.payload === payload ? Response.json(previous.result, { status: previous.status }) : reject("IDEMPOTENCY_MISMATCH");
    const snapshot = active?.id === id ? active : !closedReopened && exampleScenario !== "empty" && closed.id === id ? closedSnapshot() : null;
    if (!snapshot) return reject("NOT_FOUND", 404);
    if (data.cycle !== snapshot.cycle) return reject("STALE_CYCLE");
    if (path.endsWith("/rating")) {
      if (!Number.isInteger(data.score) || data.score < 1 || data.score > 5) return reject("VALIDATION_ERROR", 422);
      if (id === closedId && !closed.canRate) return reject("ALREADY_RATED");
      if (snapshot.status !== "closed" || !snapshot.canRate) return reject("TICKET_CLOSED");
      const result = { score: data.score, ratedAt: new Date().toISOString() };
      closed = { ...closed, canRate: false };
      closedMutations.set(key, { payload, result, status: 201 });
      return Response.json(result, { status: 201 });
    }
    if (active || snapshot.status !== "closed" || !snapshot.canReopen) return reject("REOPEN_NOT_ALLOWED");
    active = { ...snapshot, cycle: snapshot.cycle + 1, status: "new", level: "l1", assigned: false, canRate: false, canReopen: false };
    closedReopened = true;
    closedMutations.set(key, { payload, result: active, status: 200 });
    return Response.json(active);
  }
  if (path.endsWith("/file")) {
    const file = uploadedFiles.get(path.split("/")[2]);
    if (file) return new Response(await file.arrayBuffer(), { headers: { "Content-Type": "application/octet-stream", "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(file.name)}` } });
  }
  return Response.json({ error: { code: "NOT_FOUND", message: "Not found", details: null, request_id: new Headers(init?.headers).get("X-Request-Id") } }, { status: 404 });
};
