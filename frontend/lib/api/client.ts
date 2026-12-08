import { apiPath } from "@/lib/api/path.mjs";
export { apiPath } from "@/lib/api/path.mjs";

const TOKEN_KEY = "memorymesh.access-token";

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export function saveAccessToken(token: string): void {
  if (typeof window !== "undefined") window.sessionStorage.setItem(TOKEN_KEY, token);
}

export function clearAccessToken(): void {
  if (typeof window !== "undefined") window.sessionStorage.removeItem(TOKEN_KEY);
}

export function readAccessToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.sessionStorage.getItem(TOKEN_KEY);
}

export async function apiFetch<T>(
  path: string,
  init: RequestInit = {},
  options: { anonymous?: boolean; validate?: (value: unknown) => value is T } = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const token = options.anonymous ? null : readAccessToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);

  let response: Response;
  try {
    response = await fetch(apiPath(path), { ...init, headers, cache: "no-store", redirect: "manual" });
  } catch {
    throw new ApiError(0, "The MemoryMesh API could not be reached. Check that it is running and try again.");
  }

  if (response.status === 401 && typeof window !== "undefined") {
    clearAccessToken();
    window.dispatchEvent(new Event("memorymesh:session-expired"));
  }

  if (!response.ok) {
    const payload = await response.json().catch(() => null) as { detail?: unknown } | null;
    const detail = typeof payload?.detail === "string"
      ? payload.detail
      : response.status === 403
        ? "Your account does not have permission for this action."
        : `The request failed (${response.status}).`;
    throw new ApiError(response.status, detail);
  }
  if (response.status === 204) return undefined as T;
  const payload: unknown = await response.json();
  if (options.validate && !options.validate(payload)) {
    throw new ApiError(502, "The MemoryMesh API returned a response that does not match its documented schema.");
  }
  return payload as T;
}

export const endpoints = {
  login: "/api/v1/auth/login",
  me: "/api/v1/auth/me",
  memories: "/api/v1/memories",
  query: "/api/v1/memories/query",
  ingestions: "/api/v1/ingestions",
  entities: "/api/v1/entities",
  conflicts: "/api/v1/conflicts",
} as const;
