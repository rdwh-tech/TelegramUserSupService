import { ApiError } from "../api/errors";
import type { SessionResponse } from "../api/types";

export type SessionState =
  | { status: "idle" | "loading" | "ready" }
  | { status: "ended"; reason: string };

export interface SessionManager {
  start(companyId: string, initData: string): Promise<void>;
  getAccessToken(): string | null;
  getSignal(): AbortSignal;
  getSnapshot(): SessionState;
  subscribe(listener: () => void): () => void;
  clear(reason?: string): void;
}

export type SessionApi = {
  exchangeInitData(companyId: string, initData: string, options?: { signal?: AbortSignal }): Promise<SessionResponse>;
};

export function createSessionManager(api: SessionApi, onClear?: () => void): SessionManager {
  const controller = new AbortController();
  const listeners = new Set<() => void>();
  let state: SessionState = { status: "idle" };
  let company: string | null = null;
  let exchange: Promise<void> | null = null;
  let token: string | null = null;
  let expiresAt = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;

  function update(next: SessionState) {
    state = next;
    listeners.forEach((listener) => listener());
  }

  function clear(reason = "SESSION_ENDED") {
    if (state.status === "ended") return;
    token = null;
    expiresAt = 0;
    clearTimeout(timer);
    controller.abort();
    onClear?.();
    update({ status: "ended", reason });
  }

  function getAccessToken() {
    if (token && Date.now() >= expiresAt) clear("SESSION_EXPIRED");
    return token;
  }

  return {
    start(companyId, initData) {
      if (company !== null && company !== companyId.toLowerCase()) clear("COMPANY_CHANGED");
      if (state.status === "ended") return Promise.resolve();
      if (exchange) return exchange;
      company = companyId.toLowerCase();
      // Set the shared promise before notifying listeners or performing the exchange.
      exchange = Promise.resolve().then(async () => {
        if (controller.signal.aborted) return;
        try {
          if (!initData || initData.length > 16_384) throw new ApiError("INVALID_INIT_DATA");
          const response = await api.exchangeInitData(companyId, initData, { signal: controller.signal });
          if (controller.signal.aborted) return;
          const expiry = Date.parse(response.expiresAt);
          if (typeof response.accessToken !== "string" || !response.accessToken || !Number.isFinite(expiry)) throw new ApiError("UNEXPECTED_RESPONSE");
          if (expiry <= Date.now()) { clear("SESSION_EXPIRED"); return; }
          clearTimeout(timer);
          expiresAt = expiry;
          token = response.accessToken;
          timer = setTimeout(() => clear("SESSION_EXPIRED"), expiry - Date.now());
          update({ status: "ready" });
        } catch (error) {
          if (!controller.signal.aborted) clear(error instanceof ApiError ? error.code : "EXCHANGE_FAILED");
        }
      });
      timer = setTimeout(() => clear("EXCHANGE_TIMEOUT"), 30_000);
      update({ status: "loading" });
      return exchange;
    },
    getAccessToken,
    getSignal: () => controller.signal,
    getSnapshot: () => state,
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    clear,
  };
}
