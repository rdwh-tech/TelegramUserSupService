import { ApiError } from "../../api/errors";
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
  const byId = new Map(state.items.map(message => [message.id, message]));
  for (const message of messages) byId.set(message.id, message);
  return { ...state, items: [...byId.values()].sort((a, b) => a.seq - b.seq) };
}

export function applyHistoryPage(state: ChatHistory, page: MessagesPage, query: MessagesQuery): ChatHistory {
  const seqs = page.items.map(message => message.seq);
  const min = seqs.length ? Math.min(...seqs) : null;
  const max = seqs.length ? Math.max(...seqs) : null;
  if ((query.before !== undefined && max !== null && max >= query.before) ||
      (query.after !== undefined && min !== null && min <= query.after)) {
    throw new ApiError("UNEXPECTED_RESPONSE");
  }
  const merged = mergeHistory(state, page.items);
  if (query.before !== undefined) {
    return { ...merged, before: min ?? query.before, hasOlder: page.hasOlder };
  }
  if (query.after !== undefined) {
    return {
      ...merged, before: state.before ?? min, after: max ?? query.after,
      hasOlder: state.before === null ? page.hasOlder : state.hasOlder,
      hasNewer: page.hasNewer, loaded: true,
    };
  }
  return { ...merged, before: min, after: max ?? 0, hasOlder: page.hasOlder, hasNewer: page.hasNewer, loaded: true };
}
