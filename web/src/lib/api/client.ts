/**
 * Typed client for the platform API, generated from its OpenAPI spec (schema.d.ts).
 * Regenerate after backend changes: pnpm api:types
 */
import createClient, { type Middleware } from "openapi-fetch";
import type { paths } from "./schema";

export type { paths };

const CSRF_COOKIE = "vp_csrf";
const CSRF_HEADER = "x-csrf-token";

function readCookie(name: string): string | undefined {
  if (typeof document === "undefined") return undefined;
  return document.cookie
    .split("; ")
    .find((c) => c.startsWith(`${name}=`))
    ?.slice(name.length + 1);
}

/** Problem details returned by the API (application/problem+json). */
export interface ApiProblem {
  code: string;
  title: string;
  detail?: string;
  status?: number;
  errors?: { field: string; message: string }[];
}

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly problem: ApiProblem,
  ) {
    super(problem.detail ?? problem.title);
  }
}

const csrf: Middleware = {
  onRequest({ request }) {
    if (!["GET", "HEAD", "OPTIONS"].includes(request.method)) {
      const token = readCookie(CSRF_COOKIE);
      if (token) request.headers.set(CSRF_HEADER, decodeURIComponent(token));
    }
    return request;
  },
};

export const api = createClient<paths>({ baseUrl: "", credentials: "include" });
api.use(csrf);

/** Unwraps an openapi-fetch result: returns data or throws ApiError. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || !result.response.ok) {
    const problem = (result.error ?? {}) as Partial<ApiProblem>;
    throw new ApiError(result.response.status, {
      code: problem.code ?? "error",
      title: problem.title ?? "Something went wrong.",
      detail: problem.detail,
      errors: problem.errors,
    });
  }
  return result.data as T;
}
