import type { MiniappApi } from "../../api/miniapp";
import type { ClientTicket } from "../../api/types";
import type { ChatHistory } from "./history";

export interface ChatSyncOptions {
  api: Pick<MiniappApi, "miniHome" | "miniTicket" | "miniMessages">;
  ticketId: string;
  onBack(): void;
  checkSession(): boolean;
}

export interface ChatSyncResult {
  ticket: ClientTicket | null;
  history: ChatHistory;
  failed: boolean;
  loading: boolean;
  loadOlder(): void;
  retry(): void;
}

export function useChatSync(options: ChatSyncOptions): ChatSyncResult {
  throw new Error("Not implemented");
}
