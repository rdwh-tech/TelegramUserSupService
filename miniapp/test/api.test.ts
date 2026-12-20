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

  it("passes opaque cursors through and retrieves binary responses", async () => {
    const { api, fetcher } = setup();
    await api.miniNews({ cursor: "abc+/=", limit: 30 });
    expect(fetcher.mock.calls[0][0]).toBe("/api/miniapp/v1/announcements?cursor=abc%2B%2F%3D&limit=30");
    fetcher.mockResolvedValueOnce(new Response("file", { headers: { "Content-Disposition": 'attachment; filename="file.txt"' } }));
    const file = await api.miniDownload(uuid);
    expect(await file.blob.text()).toBe("file");
    expect(file.contentDisposition).toBe('attachment; filename="file.txt"');
  });
});
