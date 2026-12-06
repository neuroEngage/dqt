import createClient, { type Middleware } from "openapi-fetch";
import type { paths as RawPaths } from "./schema";
import { ApiError, parseApiError } from "./errorMessages";

// Browser sends HttpOnly cookies via `credentials: "include"`, so strip
// FastAPI's generated `cookie` (and middleware-injected `x-csrf-token` header)
// from required call-site parameters while preserving full path/query/body/response types.
type StripBrowserManagedParams<Op> = Op extends {
  parameters: infer P;
}
  ? Omit<Op, "parameters"> & {
      parameters: Omit<P, "cookie" | "header">;
    }
  : Op;

type BrowserPaths = {
  [Path in keyof RawPaths]: {
    [Method in keyof RawPaths[Path]]: StripBrowserManagedParams<
      RawPaths[Path][Method]
    >;
  };
};

let inMemoryCsrfToken: string | null = null;
let onUnauthorizedHandler: (() => void) | null = null;

export function setCsrfToken(token: string | null): void {
  inMemoryCsrfToken = token;
}

export function getCsrfToken(): string | null {
  if (typeof document !== "undefined") {
    const match = document.cookie
      .split(";")
      .map((part) => part.trim())
      .find((part) => part.startsWith("dq_csrf="));
    if (match) {
      return decodeURIComponent(match.slice("dq_csrf=".length));
    }
  }
  return inMemoryCsrfToken;
}

export function setOnUnauthorized(handler: (() => void) | null): void {
  onUnauthorizedHandler = handler;
}

const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

const authAndCsrfMiddleware: Middleware = {
  async onRequest({ request }) {
    if (UNSAFE_METHODS.has(request.method.toUpperCase())) {
      const csrf = getCsrfToken();
      if (csrf) {
        request.headers.set("x-csrf-token", csrf);
      }
    }
    return request;
  },
  async onResponse({ request, response }) {
    if (response.status === 401) {
      const url = new URL(request.url, "http://localhost");
      const isAuthCheck =
        url.pathname === "/api/v1/auth/login" ||
        url.pathname === "/api/v1/auth/me";
      if (!isAuthCheck && onUnauthorizedHandler) {
        onUnauthorizedHandler();
      }
    }
    return response;
  },
};

const baseUrl =
  typeof window !== "undefined" &&
  window.location?.origin &&
  window.location.origin !== "null"
    ? window.location.origin
    : "http://localhost";

export const apiClient = createClient<BrowserPaths>({
  baseUrl,
  credentials: "include",
  fetch: (...args) => globalThis.fetch(...args),
});

apiClient.use(authAndCsrfMiddleware);

export async function unwrap<T>(
  promise: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await promise;
  if (!response.ok || error !== undefined) {
    throw parseApiError(response.status, error);
  }
  return data as T;
}

export { ApiError };
