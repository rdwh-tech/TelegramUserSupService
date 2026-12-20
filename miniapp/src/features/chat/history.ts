import type { ClientMessage, MessagesPage, MessagesQuery } from "../../api/types";

export interface ChatHistory {
  items: ClientMessage[];
  before: number | null;
  after: number;
  hasOlder: boolean;
  hasNewer: boolean;
  loaded: boolean;
}

export const emptyHistory: ChatHistory = {
  items: [], before: null, after: 0, hasOlder: false, hasNewer: false, loaded: false,
};

export function mergeHistory(state: ChatHistory, messages: readonly ClientMessage[]): ChatHistory {
  throw new Error("Not implemented");
}

export function applyHistoryPage(state: ChatHistory, page: MessagesPage, query: MessagesQuery): ChatHistory {
  throw new Error("Not implemented");
}
