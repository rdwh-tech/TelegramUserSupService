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

export function createSessionManager(_api: SessionApi, _onClear?: () => void): SessionManager {
  throw new Error("Not implemented");
}
