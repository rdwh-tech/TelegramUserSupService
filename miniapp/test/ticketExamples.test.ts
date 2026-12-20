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
