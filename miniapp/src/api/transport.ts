export interface RequestOptions {
  signal?: AbortSignal;
}

export interface MutationOptions extends RequestOptions {
  idempotencyKey: string;
  onUploadProgress?: (loaded: number, total: number | null) => void;
}

export interface TransportRequest extends RequestOptions {
  path: string;
  method?: "GET" | "POST";
  anonymous?: boolean;
  idempotencyKey?: string;
  body?: object | FormData;
  onUploadProgress?: MutationOptions["onUploadProgress"];
}

export interface Transport {
  request(request: TransportRequest): Promise<Response>;
}

export interface TransportSession {
  getAccessToken(): string | null;
  getSignal(): AbortSignal;
  clear(reason?: string): void;
}

export function createTransport(_session: TransportSession, _fetcher: typeof fetch = fetch): Transport {
  throw new Error("Not implemented");
}
