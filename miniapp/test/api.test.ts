import { describe, expect, it, vi } from "vitest";
import { createMiniappApi } from "../src/api/miniapp";
import { createTransport } from "../src/api/transport";

const uuid = "00000000-0000-4000-8000-000000000001";
const json = () => new Response(JSON.stringify({}), { headers: { "Content-Type": "application/json" } });

function setup() {
  const controller = new AbortController();
  const clear = vi.fn(() => controller.abort());
  const fetcher = vi.fn<typeof fetch>(async () => json());
  const api = createMiniappApi(createTransport({ getAccessToken: () => "test-token", getSignal: () => controller.signal, clear }, fetcher));
  return { api, fetcher, clear };
}

describe("Mini App API", () => {
  it("uses the S3 paths and anonymous exchange, with a unique request id per request and a stable operation key", async () => {
    const { api, fetcher } = setup();
    await api.exchangeInitData(uuid, "auth_date=3&hash=original");
    await api.miniCreate({ idempotencyKey: uuid });
    await api.miniCreate({ idempotencyKey: uuid });
    const [exchange, first, second] = fetcher.mock.calls;
    expect(exchange[0]).toBe("/api/miniapp/v1/session");
    expect(JSON.parse(exchange[1]!.body as string)).toEqual({ companyId: uuid, initData: "auth_date=3&hash=original" });
    expect(new Headers(exchange[1]!.headers).has("Authorization")).toBe(false);
    expect(new Headers(exchange[1]!.headers).has("Idempotency-Key")).toBe(false);
    for (const [url, options] of [first, second]) {
      expect(url).toBe("/api/miniapp/v1/tickets");
      expect(options?.body).toBeUndefined();
      const headers = new Headers(options?.headers);
      expect(headers.get("Authorization")).toBe("Bearer test-token");
      expect(headers.get("Idempotency-Key")).toBe(uuid);
      expect(headers.get("X-Request-Id")).toMatch(/^[a-f0-9-]{36}$/);
    }
    expect(new Headers(first[1]!.headers).get("X-Request-Id")).not.toBe(new Headers(second[1]!.headers).get("X-Request-Id"));
  });

  it("ends the session on unauthorized responses and does not retry the request", async () => {
    const { api, fetcher, clear } = setup();
    fetcher.mockResolvedValueOnce(new Response(JSON.stringify({ error: { code: "UNAUTHORIZED", message: "expired", details: null, request_id: uuid } }), { status: 401 }));
    await expect(api.miniHome()).rejects.toMatchObject({ status: 401, code: "UNAUTHORIZED", request_id: uuid });
    expect(clear).toHaveBeenCalledWith("UNAUTHORIZED");
    expect(fetcher).toHaveBeenCalledOnce();
  });

  it("ends the session with start instructions if the bot requires registration", async () => {
    const { api, fetcher, clear } = setup();
    fetcher.mockResolvedValueOnce(Response.json({ error: { code: "BOT_START_REQUIRED", message: "Start required", details: null, request_id: uuid } }, { status: 403 }));
    await expect(api.miniTicket(uuid)).rejects.toMatchObject({ status: 403, code: "BOT_START_REQUIRED" });
    expect(clear).toHaveBeenCalledWith("BOT_START_REQUIRED");
  });

  it("passes opaque cursors through and retrieves binary responses", async () => {
    const { api, fetcher } = setup();
    await api.miniNews({ cursor: "abc+/=", limit: 30 });
    expect(fetcher.mock.calls[0][0]).toBe("/api/miniapp/v1/announcements?cursor=abc%2B%2F%3D&limit=30");
    fetcher.mockResolvedValueOnce(new Response("file", { headers: { "Content-Disposition": 'attachment; filename="file.txt"' } }));
    const file = await api.miniDownload(uuid);
    expect(await file.blob.text()).toBe("file");
    expect(file.contentDisposition).toBe('attachment; filename="file.txt"');
    expect(new Headers(fetcher.mock.calls[1][1]?.headers).get("Authorization")).toMatch(/^Bearer /);
    expect(fetcher.mock.calls[1][0]).toBe(`/api/miniapp/v1/attachments/${uuid}/file`);
  });
});

describe("Request cancellation and multipart", () => {
  it("propagates cancellation and never starts an already cancelled request", async () => {
    const { api, fetcher } = setup();
    const controller = new AbortController();
    controller.abort();
    await expect(api.miniHome({ signal: controller.signal })).rejects.toMatchObject({ name: "AbortError" });
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("sends files as repeated multipart fields with the original operation key", async () => {
    const { api, fetcher } = setup();
    const files = [new File(["first"], "first.txt"), new File(["second"], "second.txt")];
    await api.miniSend(uuid, { cycle: 3, files, text: "description" }, { idempotencyKey: uuid });
    const [url, options] = fetcher.mock.calls[0];
    expect(url).toBe(`/api/miniapp/v1/tickets/${uuid}/messages`);
    const form = options!.body as FormData;
    expect(form.get("cycle")).toBe("3");
    expect(form.get("text")).toBe("description");
    expect(form.getAll("files")).toEqual(files);
    expect(new Headers(options?.headers).has("Content-Type")).toBe(false);
  });

  it("handles a proxy error without JSON and respects Retry-After", async () => {
    const { api, fetcher, clear } = setup();
    fetcher.mockResolvedValueOnce(new Response("<html>Service unavailable</html>", { status: 503, headers: { "Retry-After": "12" } }));
    await expect(api.miniHome()).rejects.toMatchObject({ code: "HTTP_503", retryAfterMs: 12000 });
    expect(clear).not.toHaveBeenCalled();
    expect(fetcher).toHaveBeenCalledOnce();
  });
});

describe("Upload progress", () => {
  it("reports byte progress and aborts the XMLHttpRequest when the session ends", async () => {
    const controller = new AbortController();
    const progress = vi.fn();
    class MockXHR {
      upload: { onprogress?: (event: ProgressEvent) => void } = {};
      onabort?: () => void;
      onloadend?: () => void;
      open = vi.fn();
      setRequestHeader = vi.fn();
      send() { this.upload.onprogress?.(new ProgressEvent("progress", { loaded: 10, total: 20, lengthComputable: true })); }
      abort() { this.onabort?.(); this.onloadend?.(); }
    }
    vi.stubGlobal("XMLHttpRequest", MockXHR);
    try {
      const api = createMiniappApi(createTransport({ getAccessToken: () => "test-token", getSignal: () => controller.signal, clear: () => controller.abort() }));
      const pending = api.miniSend(uuid, { cycle: 1, files: [new File(["file"], "file.txt")] }, { idempotencyKey: uuid, onUploadProgress: progress });
      expect(progress).toHaveBeenCalledWith(10, 20);
      controller.abort();
      await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("Other S3 operations", () => {
  it("maps FAQ, ticket, history, text, rating and reopen to their contract paths and bodies", async () => {
    const { api, fetcher } = setup();
    const options = { idempotencyKey: uuid };
    await api.miniFAQ();
    await api.miniTicket(uuid);
    await api.miniMessages(uuid, { after: 0 });
    await api.miniSend(uuid, { cycle: 2, text: "hello" }, options);
    await api.miniRate(uuid, 2, 5, options);
    await api.miniReopen(uuid, 2, options);
    expect(fetcher.mock.calls.map(([url, init]) => [url, init?.method, init?.body])).toEqual([
      ["/api/miniapp/v1/faq", "GET", undefined],
      [`/api/miniapp/v1/tickets/${uuid}`, "GET", undefined],
      [`/api/miniapp/v1/tickets/${uuid}/messages?after=0`, "GET", undefined],
      [`/api/miniapp/v1/tickets/${uuid}/messages`, "POST", JSON.stringify({ cycle: 2, text: "hello" })],
      [`/api/miniapp/v1/tickets/${uuid}/rating`, "POST", JSON.stringify({ cycle: 2, score: 5 })],
      [`/api/miniapp/v1/tickets/${uuid}/reopen`, "POST", JSON.stringify({ cycle: 2 })],
    ]);
  });
});

it("checks message and announcement pagination boundaries before sending requests", async () => {
  const { api, fetcher } = setup();
  await api.miniMessages(uuid, { before: 1, limit: 1 });
  await api.miniMessages(uuid, { after: 0, limit: 100 });
  await api.miniNews({ limit: 100 });
  expect(fetcher.mock.calls.map(call => call[0])).toEqual([
    `/api/miniapp/v1/tickets/${uuid}/messages?before=1&limit=1`,
    `/api/miniapp/v1/tickets/${uuid}/messages?after=0&limit=100`,
    "/api/miniapp/v1/announcements?limit=100",
  ]);
  await expect(api.miniMessages(uuid, { before: 0 })).rejects.toMatchObject({ code: "INVALID_PAGINATION" });
  await expect(api.miniMessages(uuid, { after: -1 })).rejects.toMatchObject({ code: "INVALID_PAGINATION" });
  await expect(api.miniMessages(uuid, { before: 2, after: 0 } as never)).rejects.toMatchObject({ code: "INVALID_PAGINATION" });
  await expect(api.miniMessages(uuid, { limit: 101 })).rejects.toMatchObject({ code: "INVALID_PAGINATION" });
  await expect(api.miniNews({ limit: 0 })).rejects.toMatchObject({ code: "INVALID_PAGINATION" });
  expect(fetcher).toHaveBeenCalledTimes(3);
});
