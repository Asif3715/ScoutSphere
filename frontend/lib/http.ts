import { API_URL } from "@/lib/api";

export type User = {
  id: string;
  email: string;
  full_name: string;
  account_type: string;
  platform_role: string | null;
  is_active: boolean;
};

export type TokenResponse = {
  access_token: string;
  expires_in: number;
  user: User;
};

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: { field: string; message: string }[],
  ) {
    super(message);
  }
}

// The access token lives only in memory (never localStorage). The refresh token is an
// httpOnly cookie the browser sends automatically; JS cannot read it.
let accessToken: string | null = null;
let activeOrgId: string | null = null;
let refreshInFlight: Promise<TokenResponse | null> | null = null;

export const setAccessToken = (t: string | null) => (accessToken = t);
export const getAccessToken = () => accessToken;
export const setActiveOrg = (id: string | null) => (activeOrgId = id);

async function parseError(res: Response): Promise<ApiError> {
  try {
    const body = await res.json();
    const e = body.error ?? {};
    return new ApiError(
      res.status,
      e.code ?? "error",
      e.message ?? res.statusText,
      e.details,
    );
  } catch {
    return new ApiError(res.status, "error", res.statusText);
  }
}

/** Exchanges the refresh cookie for a new access token. Concurrent callers share one request. */
export function refreshSession(): Promise<TokenResponse | null> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const res = await fetch(`${API_URL}/api/v1/auth/refresh`, {
          method: "POST",
          credentials: "include",
        });
        if (!res.ok) {
          accessToken = null;
          return null;
        }
        const data: TokenResponse = await res.json();
        accessToken = data.access_token;
        return data;
      } catch {
        accessToken = null;
        return null;
      } finally {
        refreshInFlight = null;
      }
    })();
  }
  return refreshInFlight;
}

/** Fired when the session ends under us (refresh failed): the auth provider signs out. */
export const SESSION_EXPIRED = "scoutsphere:session-expired";

/** fetch() against the API with the session attached; on 401 refreshes once and replays. */
async function authedFetch(
  path: string,
  init: RequestInit & { json?: unknown; auth?: boolean } = {},
): Promise<Response> {
  const { json, auth = true, ...rest } = init;

  const send = () => {
    const headers = new Headers(rest.headers);
    if (json !== undefined) headers.set("Content-Type", "application/json");
    if (auth && accessToken)
      headers.set("Authorization", `Bearer ${accessToken}`);
    if (auth && activeOrgId) headers.set("X-Organization-Id", activeOrgId);
    return fetch(`${API_URL}/api/v1${path}`, {
      ...rest,
      headers,
      credentials: "include",
      body: json !== undefined ? JSON.stringify(json) : rest.body,
    });
  };

  const hadSession = auth && accessToken !== null;
  let res = await send();
  if (res.status === 401 && auth) {
    // Access token expired: try one silent refresh, then replay the request once.
    if (await refreshSession()) res = await send();
    else if (hadSession && typeof window !== "undefined")
      window.dispatchEvent(new Event(SESSION_EXPIRED));
  }
  return res;
}

export async function apiFetch<T>(
  path: string,
  init: RequestInit & { json?: unknown; auth?: boolean } = {},
): Promise<T> {
  const res = await authedFetch(path, init);
  if (!res.ok) throw await parseError(res);
  return res.status === 204 ? (undefined as T) : res.json();
}

export type StreamEvent = { type: string } & Record<string, unknown>;

/**
 * Splits Server-Sent Events text into events. Returns the parsed events and whatever
 * trailing text is not a complete event yet (keep it and prepend the next chunk).
 */
export function parseSse(buffer: string): {
  events: StreamEvent[];
  rest: string;
} {
  const events: StreamEvent[] = [];
  const blocks = buffer.replace(/\r\n/g, "\n").split("\n\n");
  const rest = blocks.pop() ?? "";
  for (const block of blocks) {
    const data = block
      .split("\n")
      .filter((l) => l.startsWith("data:"))
      .map((l) => l.slice(5).trimStart())
      .join("\n");
    if (!data) continue;
    try {
      events.push(JSON.parse(data));
    } catch {
      // a malformed event is skipped rather than ending the stream
    }
  }
  return { events, rest };
}

/**
 * POSTs and reads a Server-Sent Events response, calling `onEvent` for each event as it
 * arrives. Errors before the stream starts (403, 404, 409, 503...) throw an ApiError.
 * Abort with `signal` to stop reading.
 */
export async function apiStream(
  path: string,
  json: unknown,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await authedFetch(path, {
    method: "POST",
    json,
    signal,
    headers: { Accept: "text/event-stream" },
  });
  if (!res.ok) throw await parseError(res);
  if (!res.body) throw new ApiError(500, "no_stream", "No response stream");
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    const parsed = parseSse(buffer + value);
    buffer = parsed.rest;
    parsed.events.forEach(onEvent);
  }
  parseSse(buffer + "\n\n").events.forEach(onEvent);
}
