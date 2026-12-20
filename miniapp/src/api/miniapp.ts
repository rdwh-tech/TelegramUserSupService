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

export function createMiniappApi(_transport: Transport): MiniappApi {
  throw new Error("Not implemented");
}
