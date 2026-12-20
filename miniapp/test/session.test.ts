import { afterEach, describe, expect, it, vi } from "vitest";
import { createSessionManager } from "../src/app/session";

const companyId = "a0b1c2d3-0123-4567-89ab-cdef01234567";
const initData = "auth_date=123&hash=example";

function setup() {
  const exchangeInitData = vi.fn(async () => ({
    accessToken: "test-token",
    expiresAt: new Date(Date.now() + 60_000).toISOString(),
  }));
  const clearCache = vi.fn();
  const session = createSessionManager({ exchangeInitData }, clearCache);
  return { session, exchangeInitData, clearCache };
}

afterEach(() => vi.useRealTimers());

describe("Mini App session", () => {
  it("shares the exchange across two calls and keeps the original initData", async () => {
    const { session, exchangeInitData } = setup();
    await Promise.all([session.start(companyId, initData), session.start(companyId, initData)]);
    expect(exchangeInitData).toHaveBeenCalledOnce();
    expect(exchangeInitData).toHaveBeenCalledWith(companyId, initData, { signal: expect.any(AbortSignal) });
    expect(session.getAccessToken()).toBe("test-token");
    session.clear();
  });

  it("expires the token, cancels requests and clears session data", async () => {
    vi.useFakeTimers();
    const { session, clearCache } = setup();
    await session.start(companyId, initData);
    const signal = session.getSignal();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(session.getAccessToken()).toBeNull();
    expect(signal.aborted).toBe(true);
    expect(clearCache).toHaveBeenCalledOnce();
    expect(session.getSnapshot()).toMatchObject({ status: "ended", reason: "SESSION_EXPIRED" });
  });

  it("does not repeat an exchange whose response was lost", async () => {
    const { session, exchangeInitData } = setup();
    exchangeInitData.mockRejectedValueOnce(new Error("network error"));
    await session.start(companyId, initData);
    await session.start(companyId, initData);
    expect(exchangeInitData).toHaveBeenCalledOnce();
    expect(session.getAccessToken()).toBeNull();
    expect(session.getSnapshot()).toMatchObject({ status: "ended" });
  });

  it("invalidates an in-flight exchange when the company changes", async () => {
    const { session, exchangeInitData, clearCache } = setup();
    const first = session.start(companyId, initData);
    await Promise.resolve();
    const signal = session.getSignal();
    await session.start("00000000-0000-4000-8000-000000000001", initData);
    await first;
    expect(signal.aborted).toBe(true);
    expect(session.getAccessToken()).toBeNull();
    expect(exchangeInitData).toHaveBeenCalledOnce();
    expect(clearCache).toHaveBeenCalledOnce();
  });
});

describe("Exchange timeout", () => {
  it("ends the session if the server never responds", async () => {
    vi.useFakeTimers();
    const { session, exchangeInitData } = setup();
    exchangeInitData.mockImplementationOnce(() => new Promise(() => {}));
    void session.start(companyId, initData);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(session.getSignal().aborted).toBe(true);
    expect(session.getSnapshot()).toEqual({ status: "ended", reason: "EXCHANGE_TIMEOUT" });
    expect(session.getAccessToken()).toBeNull();
  });
});
