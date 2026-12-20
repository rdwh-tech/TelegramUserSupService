import { ApiError } from "./errors";
import type { MutationOptions, RequestOptions, Transport } from "./transport";
import type {
  ClientMessage, ClientTicket, DownloadedFile, FAQItem, HomeResponse, MessagesPage,
  MessagesQuery, NewsPage, NewsQuery, RatingResponse, SendMessage, SessionResponse,
} from "./types";

export interface MiniappApi {
  exchangeInitData(companyId: string, initData: string, options?: RequestOptions): Promise<SessionResponse>;
  miniHome(options?: RequestOptions): Promise<HomeResponse>;
  miniFAQ(options?: RequestOptions): Promise<FAQItem[]>;
  miniNews(query?: NewsQuery, options?: RequestOptions): Promise<NewsPage>;
  miniCreate(options: MutationOptions): Promise<ClientTicket>;
  miniTicket(ticketId: string, options?: RequestOptions): Promise<ClientTicket>;
  miniMessages(ticketId: string, query?: MessagesQuery, options?: RequestOptions): Promise<MessagesPage>;
  miniSend(ticketId: string, message: SendMessage, options: MutationOptions): Promise<ClientMessage>;
  miniDownload(attachmentId: string, options?: RequestOptions): Promise<DownloadedFile>;
  miniRate(ticketId: string, cycle: number, score: number, options: MutationOptions): Promise<RatingResponse>;
  miniReopen(ticketId: string, cycle: number, options: MutationOptions): Promise<ClientTicket>;
}

function queryString(query: object): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined) params.set(key, String(value));
  }
  return params.size ? `?${params}` : "";
}

function validateLimit(limit: number | undefined) {
  if (limit !== undefined && (!Number.isInteger(limit) || limit < 1 || limit > 100)) throw new ApiError("INVALID_PAGINATION", 422);
}

export function createMiniappApi(transport: Transport): MiniappApi {
  const ticketPath = (ticketId: string) => `/tickets/${encodeURIComponent(ticketId)}`;
  async function json<T>(request: Parameters<Transport["request"]>[0]): Promise<T> {
    const response = await transport.request(request);
    try {
      const value = await response.json();
      if (value === null || typeof value !== "object") throw new Error();
      return value as T;
    } catch {
      throw new ApiError("UNEXPECTED_RESPONSE", response.status);
    }
  }

  return {
    exchangeInitData: (companyId, initData, options) => json({ ...options, path: "/session", method: "POST", anonymous: true, body: { companyId, initData } }),
    miniHome: (options) => json({ ...options, path: "/home" }),
    miniFAQ: (options) => json({ ...options, path: "/faq" }),
    async miniNews(query = {}, options) {
      validateLimit(query.limit);
      return json({ ...options, path: `/announcements${queryString(query)}` });
    },
    miniCreate: (options) => json({ ...options, path: "/tickets", method: "POST" }),
    miniTicket: (id, options) => json({ ...options, path: ticketPath(id) }),
    async miniMessages(id, query = {}, options) {
      validateLimit(query.limit);
      const { before, after } = query;
      if ((before !== undefined && (!Number.isSafeInteger(before) || before < 1 || after !== undefined)) ||
          (after !== undefined && (!Number.isSafeInteger(after) || after < 0))) throw new ApiError("INVALID_PAGINATION", 422);
      return json({ ...options, path: `${ticketPath(id)}/messages${queryString(query)}` });
    },
    miniSend(id, message, options) {
      let body: object | FormData = { cycle: message.cycle, text: message.text };
      if (message.files) {
        const form = new FormData();
        form.append("cycle", String(message.cycle));
        for (const file of message.files) form.append("files", file);
        if (message.text !== undefined) form.append("text", message.text);
        body = form;
      }
      return json({ ...options, path: `${ticketPath(id)}/messages`, method: "POST", body });
    },
    async miniDownload(id, options) {
      const response = await transport.request({ ...options, path: `/attachments/${encodeURIComponent(id)}/file` });
      return { blob: await response.blob(), contentDisposition: response.headers.get("Content-Disposition") };
    },
    miniRate: (id, cycle, score, options) => json({ ...options, path: `${ticketPath(id)}/rating`, method: "POST", body: { cycle, score } }),
    miniReopen: (id, cycle, options) => json({ ...options, path: `${ticketPath(id)}/reopen`, method: "POST", body: { cycle } }),
  };
}
