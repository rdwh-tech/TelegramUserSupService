import { ApiError, readApiError } from "./errors";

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

const PREFIX = "/api/miniapp/v1";
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function upload(url: string, init: RequestInit, progress: NonNullable<MutationOptions["onUploadProgress"]>): Promise<Response> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const signal = init.signal!;
    signal.throwIfAborted();
    xhr.open("POST", url);
    new Headers(init.headers).forEach((value, name) => xhr.setRequestHeader(name, value));
    xhr.responseType = "blob";
    const abort = () => xhr.abort();
    signal.addEventListener("abort", abort, { once: true });
    xhr.onloadend = () => signal.removeEventListener("abort", abort);
    xhr.onabort = () => reject(new DOMException("Request aborted", "AbortError"));
    xhr.onerror = () => reject(new ApiError("NETWORK_ERROR"));
    xhr.upload.onprogress = (event) => progress(event.loaded, event.lengthComputable ? event.total : null);
    xhr.onload = () => {
      const headers = new Headers();
      for (const line of xhr.getAllResponseHeaders().trim().split(/\r?\n/)) {
        const separator = line.indexOf(":");
        if (separator > 0) headers.append(line.slice(0, separator), line.slice(separator + 1).trim());
      }
      if (xhr.status === 0) { reject(new ApiError("NETWORK_ERROR")); return; }
      const body = [204, 205, 304].includes(xhr.status) ? null : xhr.response;
      resolve(new Response(body, { status: xhr.status, headers }));
    };
    xhr.send(init.body as FormData);
  });
}

export function createTransport(session: TransportSession, fetcher: typeof fetch = fetch): Transport {
  return {
    async request(request) {
      const method = request.method ?? "GET";
      const requestId = crypto.randomUUID();
      const headers = new Headers({ "X-Request-Id": requestId });
      const multipart = request.body instanceof FormData;
      const signal = request.signal
        ? AbortSignal.any([session.getSignal(), request.signal])
        : session.getSignal();
      signal.throwIfAborted();
      if (!request.anonymous) {
        const token = session.getAccessToken();
        if (!token) throw new ApiError("UNAUTHORIZED", 401);
        headers.set("Authorization", `Bearer ${token}`);
        if (method === "POST") {
          if (!request.idempotencyKey || !UUID.test(request.idempotencyKey)) throw new ApiError("INVALID_IDEMPOTENCY_KEY");
          headers.set("Idempotency-Key", request.idempotencyKey);
        }
      }
      let body: BodyInit | undefined;
      if (multipart) body = request.body as FormData;
      else if (request.body !== undefined) {
        headers.set("Content-Type", "application/json");
        body = JSON.stringify(request.body);
      }
      const url = PREFIX + request.path;
      const init: RequestInit = { method, headers, body, signal, credentials: "omit", cache: "no-store", redirect: "error" };
      let response: Response;
      try {
        // Injected fetchers (local examples/tests) also handle multipart.
        response = multipart && request.onUploadProgress && fetcher === fetch
          ? await upload(url, init, request.onUploadProgress)
          : await fetcher(url, init);
      } catch (error) {
        signal.throwIfAborted();
        if (error instanceof ApiError) throw error;
        throw new ApiError("NETWORK_ERROR");
      }
      signal.throwIfAborted();
      if (!response.ok) {
        const error = await readApiError(response, requestId);
        signal.throwIfAborted();
        if (!request.anonymous && (response.status === 401 || error.code === "BOT_UNAVAILABLE" || error.code === "BOT_START_REQUIRED")) {
          session.clear(response.status === 401 && error.code === "HTTP_401" ? "UNAUTHORIZED" : error.code);
        }
        throw error;
      }
      // Buffer the response while its session is still valid, including downloads.
      const data = await response.arrayBuffer().catch(() => { signal.throwIfAborted(); throw new ApiError("NETWORK_ERROR"); });
      if (!request.anonymous && !session.getAccessToken()) throw new ApiError("UNAUTHORIZED", 401);
      signal.throwIfAborted();
      return new Response([204, 205, 304].includes(response.status) ? null : data, { headers: response.headers, status: response.status });
    },
  };
}
