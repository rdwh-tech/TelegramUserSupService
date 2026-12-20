export interface Entity {
  type: "bold" | "italic" | "strikethrough" | "code" | "pre" | "text_link";
  offset: number;
  length: number;
  url?: string;
}

export interface RichText {
  text: string;
  entities: Entity[];
}

export interface SessionResponse {
  accessToken: string;
  expiresAt: string;
}

export interface ClientTicket {
  id: string;
  ticketNumber: number;
  status: "new" | "in_progress" | "waiting_client" | "closed";
  level: "l1" | "l2";
  cycle: number;
  assigned: boolean;
  canRate: boolean;
  canReopen: boolean;
  createdAt: string;
}

export interface ClientFile {
  id: string;
  fileName: string;
  fileSizeBytes: number;
  fileType: "photo" | "document";
  mimeType: string;
}

export interface ClientMessage extends RichText {
  id: string;
  ticketId: string;
  seq: number;
  sender: "client" | "operator";
  attachments: ClientFile[];
  createdAt: string;
}

export interface HomeResponse {
  companyName: string;
  welcome: RichText;
  active: ClientTicket | null;
  lastClosed: ClientTicket | null;
  pendingRatingId: string | null;
}

export interface FAQItem {
  id: string;
  question: string;
  answer: RichText;
}

export interface Announcement {
  id: string;
  publishedAt: string;
  body: RichText;
}

export interface NewsPage {
  items: Announcement[];
  nextCursor: string | null;
}

export interface MessagesPage {
  ticket: ClientTicket;
  items: ClientMessage[];
  hasOlder: boolean;
  hasNewer: boolean;
}

export interface NewsQuery {
  cursor?: string;
  limit?: number;
}

export type MessagesQuery = { limit?: number } & (
  { before?: number; after?: never } | { after?: number; before?: never }
);

export type SendMessage = { cycle: number } & (
  { text: string; files?: never } | { files: readonly File[]; text?: string }
);

export interface RatingResponse {
  score: number;
  ratedAt: string;
}

export interface DownloadedFile {
  blob: Blob;
  contentDisposition: string | null;
}

export function isRichText(value: unknown): value is RichText {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Partial<RichText>;
  return typeof candidate.text === "string" && Array.isArray(candidate.entities);
}
