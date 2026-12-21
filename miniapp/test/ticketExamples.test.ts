import { afterEach, describe, expect, it, vi } from "vitest";
import { createMiniappApi } from "../src/api/miniapp";
import { createTransport } from "../src/api/transport";

const closedId = "00000004-0000-4000-8000-000000000002";

afterEach(() => { vi.unstubAllEnvs(); vi.resetModules(); });

describe("Local ticket examples", () => {
  it("creates once, returns the same snapshot on retry and keeps home consistent", async () => {
    vi.stubEnv("VITE_MINIAPP_EXAMPLE_SCENARIO", "no-ticket");
    const { exampleFetch } = await import("../src/api/examples");
    const api = createMiniappApi(createTransport({ getAccessToken: () => "example", getSignal: () => new AbortController().signal, clear: () => {} }, exampleFetch));
    expect((await api.miniHome()).active).toBeNull();
    const options = { idempotencyKey: crypto.randomUUID() };
    const created = await api.miniCreate(options);
    expect(created).toMatchObject({ status: "new", level: "l1", assigned: false, cycle: 1 });
    expect(await api.miniTicket(created.id)).toEqual(created);
    expect((await api.miniHome()).active).toEqual(created);
    expect(await api.miniCreate(options)).toEqual(created);
    await expect(api.miniCreate({ idempotencyKey: crypto.randomUUID() })).rejects.toMatchObject({ code: "CLIENT_ACTIVE_TICKET_EXISTS", status: 409 });
    expect(await api.miniTicket(closedId)).toMatchObject({ id: closedId, status: "closed" });
    await expect(api.miniTicket(crypto.randomUUID())).rejects.toMatchObject({ code: "NOT_FOUND", status: 404 });
  });
});

it("serves exclusive history pages and preserves the true ticket snapshot", async () => {
  vi.stubEnv("VITE_MINIAPP_EXAMPLE_SCENARIO", "chat-history");
  const { exampleFetch } = await import("../src/api/examples");
  const api = createMiniappApi(createTransport({ getAccessToken: () => "example", getSignal: () => new AbortController().signal, clear: () => {} }, exampleFetch));
  const id = (await api.miniHome()).active!.id;
  const latest = await api.miniMessages(id);
  expect(latest.items).toHaveLength(30);
  expect(latest).toMatchObject({ hasOlder: true, hasNewer: false });
  const older = await api.miniMessages(id, { before: latest.items[0].seq, limit: 2 });
  expect(older.items.map(item => item.seq)).toEqual([7, 9]);
  const newer = await api.miniMessages(id, { after: 9, limit: 1 });
  expect(newer.items.map(item => item.seq)).toEqual([11]);
  expect(newer.hasNewer).toBe(true);
  const empty = await api.miniMessages(id, { after: latest.items.at(-1)!.seq });
  expect(empty).toMatchObject({ items: [], hasNewer: false });
  expect((await api.miniMessages(closedId)).ticket.status).toBe("closed");
  await expect(api.miniMessages(crypto.randomUUID())).rejects.toMatchObject({ status: 404 });
});

it("returns the same sent message on retry and includes it exactly once in history", async () => {
  const { exampleFetch } = await import("../src/api/examples");
  const api = createMiniappApi(createTransport({ getAccessToken: () => "example", getSignal: () => new AbortController().signal, clear: () => {} }, exampleFetch));
  const active = (await api.miniHome()).active!;
  const options = { idempotencyKey: crypto.randomUUID() };
  const payload = { cycle: active.cycle, text: "Привет" };
  const sent = await api.miniSend(active.id, payload, options);
  expect(await api.miniSend(active.id, payload, options)).toEqual(sent);
  expect((await api.miniMessages(active.id)).items.filter(item => item.id === sent.id)).toEqual([sent]);
  await expect(api.miniSend(active.id, { ...payload, text: "Другой текст" }, options)).rejects.toMatchObject({ code: "IDEMPOTENCY_MISMATCH" });
});


it("stores uploaded files in order, returns original bytes and rejects a different payload on retry", async () => {
  const { exampleFetch } = await import("../src/api/examples");
  const api = createMiniappApi(createTransport({ getAccessToken: () => "example", getSignal: () => new AbortController().signal, clear: () => {} }, exampleFetch));
  const active = (await api.miniHome()).active!;
  const options = { idempotencyKey: crypto.randomUUID() };
  const payload = { cycle: active.cycle, files: [new File(["first"], "first.txt"), new File(["second"], "second.pdf")] };
  const sent = await api.miniSend(active.id, payload, options);
  expect(sent.attachments.map(file => file.fileName)).toEqual(["first.txt", "second.pdf"]);
  expect(await api.miniSend(active.id, payload, options)).toEqual(sent);
  expect(await (await api.miniDownload(sent.attachments[0].id)).blob.text()).toBe("first");
  await expect(api.miniSend(active.id, { ...payload, files: [new File(["other"], "first.txt"), payload.files[1]] }, options)).rejects.toMatchObject({ code: "IDEMPOTENCY_MISMATCH" });
});

it("rates once per ticket and reopens the same history with a new cycle", async () => {
  vi.stubEnv("VITE_MINIAPP_EXAMPLE_SCENARIO", "no-ticket");
  const { exampleFetch } = await import("../src/api/examples");
  const api = createMiniappApi(createTransport({ getAccessToken: () => "example", getSignal: () => new AbortController().signal, clear: () => {} }, exampleFetch));
  const closed = await api.miniTicket(closedId);
  const before = await api.miniMessages(closedId);
  const ratingKey = { idempotencyKey: crypto.randomUUID() };
  const rating = await api.miniRate(closedId, closed.cycle, 5, ratingKey);
  expect(await api.miniRate(closedId, closed.cycle, 5, ratingKey)).toEqual(rating);
  expect((await api.miniHome()).pendingRatingId).toBeNull();
  await expect(api.miniRate(closedId, closed.cycle, 1, { idempotencyKey: crypto.randomUUID() })).rejects.toMatchObject({ code: "ALREADY_RATED" });
  const reopenKey = { idempotencyKey: crypto.randomUUID() };
  const reopened = await api.miniReopen(closedId, closed.cycle, reopenKey);
  expect(reopened).toMatchObject({ id: closedId, cycle: closed.cycle + 1, status: "new", level: "l1", assigned: false, canRate: false, canReopen: false });
  expect(await api.miniReopen(closedId, closed.cycle, reopenKey)).toEqual(reopened);
  expect((await api.miniHome()).active).toEqual(reopened);
  expect((await api.miniMessages(closedId)).items).toEqual(before.items);
});
