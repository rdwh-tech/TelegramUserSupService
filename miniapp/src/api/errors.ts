export interface ErrorEnvelope {
  error: {
    code: string;
    message: string;
    details: Record<string, unknown> | null;
    request_id: string;
  };
}

export class ApiError extends Error {
  constructor(
    public readonly code: string,
    public readonly status = 0,
    public readonly details: Record<string, unknown> | null = null,
    public readonly request_id: string | null = null,
    public readonly retryAfterMs: number | null = null,
    message = code,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export function retryAfterMs(value: string | null): number | null {
  if (!value) return null;
  if (/^\d+$/.test(value)) return Number(value) * 1000;
  const date = Date.parse(value);
  return Number.isFinite(date) ? Math.max(0, date - Date.now()) : null;
}

export async function readApiError(response: Response, requestId: string): Promise<ApiError> {
  const retry = retryAfterMs(response.headers.get("Retry-After"));
  const body: Partial<ErrorEnvelope> | null = await response.json().catch(() => null);
  const error = body?.error;
  const code = typeof error?.code === "string" ? error.code : `HTTP_${response.status}`;
  const details = error?.details && typeof error.details === "object" ? error.details : null;
  return new ApiError(code, response.status, details, typeof error?.request_id === "string" ? error.request_id : requestId, retry, typeof error?.message === "string" ? error.message : code);
}

export function recoveryDelay(error: unknown, previousFailures: number): number {
  const delays = [4_000, 8_000, 16_000, 30_000];
  return error instanceof ApiError && error.retryAfterMs !== null
    ? error.retryAfterMs
    : delays[Math.min(previousFailures, delays.length - 1)];
}
