/**
 * The Vault | Authentication transport
 * -----------------------------------------------------------------------------
 * Every call to /api/auth, and the CSRF token that state-changing requests
 * elsewhere in the app also need.
 *
 * The session itself is a cookie the server sets and this code never reads: it
 * is HttpOnly, which is the point. What this module holds is the *other* half,
 * the CSRF token, which lives in a readable cookie precisely so it can be
 * echoed back in a header. A page on another origin can cause the browser to
 * send the session cookie but cannot read the CSRF one to build the header.
 */

import { AuthApiError, type AuthPolicy, type Session } from "./types";
import type { Role, SessionUser } from "@/types/domain";

const AUTH_BASE = "/api/auth";
const CSRF_COOKIE = "vault_csrf";
const CSRF_HEADER = "X-CSRF-Token";

/**
 * The CSRF token, read from the cookie the server set.
 *
 * Read fresh on every call rather than cached, because a login, a logout or a
 * session that expired in another tab all change it, and a stale copy produces
 * a 403 that looks like a bug.
 */
export function csrfToken(): string {
  const match = document.cookie.match(
    new RegExp(`(?:^|;\\s*)${CSRF_COOKIE}=([^;]*)`),
  );
  return match?.[1] ? decodeURIComponent(match[1]) : "";
}

/** Headers for any request that changes something. Exported for /ask and /upload. */
export function mutationHeaders(extra?: Record<string, string>): Record<string, string> {
  return { [CSRF_HEADER]: csrfToken(), ...extra };
}

/** Narrower than RequestInit on purpose: headers are always a plain record
 *  here, which is what lets them be merged rather than replaced. */
interface AuthRequestInit extends Omit<RequestInit, "body" | "headers"> {
  body?: unknown;
  headers?: Record<string, string>;
}

async function request(path: string, init: AuthRequestInit = {}): Promise<unknown> {
  const { body, ...rest } = init;
  const method = rest.method ?? (body === undefined ? "GET" : "POST");

  let response: Response;
  try {
    response = await fetch(`${AUTH_BASE}${path}`, {
      ...rest,
      method,
      // Same-origin in every real deployment, and through the dev proxy too.
      // Named explicitly so a future cross-origin build does not silently stop
      // sending the session.
      credentials: "same-origin",
      headers: {
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
        ...(method === "GET" ? {} : mutationHeaders()),
        ...rest.headers,
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    // The network, not the server. Distinguished because the advice differs:
    // one is "try again", the other is "this will not work until something
    // changes".
    throw new AuthApiError(
      {
        code: "network_error",
        message: "Could not reach The Vault. Check your connection and try again.",
      },
      0,
    );
  }

  const payload: unknown = await response.json().catch(() => null);

  if (!response.ok) {
    throw new AuthApiError(
      errorBody(payload, response.status),
      response.status,
      retryAfterSeconds(response),
    );
  }

  return payload;
}

/**
 * Pulls an error out of whatever the server sent.
 *
 * Three shapes have to be handled: this API's `{error: {...}}`, FastAPI's own
 * `{detail: {...}}` from a dependency that raised, and anything unrecognisable.
 * The last one still has to produce a sentence a person can read.
 */
function errorBody(payload: unknown, status: number) {
  if (isRecord(payload)) {
    const candidate = payload.error ?? payload.detail;
    if (isRecord(candidate) && typeof candidate.message === "string") {
      return {
        code: typeof candidate.code === "string" ? candidate.code : "error",
        message: candidate.message,
        field: typeof candidate.field === "string" ? candidate.field : undefined,
      };
    }
    // FastAPI's request-validation errors arrive as a list under `detail`.
    // They name internal field paths, so they are not shown as-is.
    if (Array.isArray(payload.detail)) {
      return { code: "invalid_input", message: "Check the form and try again." };
    }
  }

  return {
    code: "error",
    message:
      status >= 500
        ? "The Vault is having trouble right now. Try again shortly."
        : "That did not work. Try again.",
  };
}

function retryAfterSeconds(response: Response): number | undefined {
  const header = response.headers.get("Retry-After");
  if (!header) return undefined;
  const seconds = Number.parseInt(header, 10);
  return Number.isFinite(seconds) ? seconds : undefined;
}

/* ------------------------------------------------------------------ parsing */

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function parseUser(value: unknown): SessionUser | null {
  if (!isRecord(value)) return null;

  const { id, email, name, role } = value;
  if (typeof id !== "string" || typeof email !== "string") return null;

  return {
    id,
    email,
    name: typeof name === "string" && name ? name : email,
    // An unrecognised role is treated as the least privileged one. A server
    // that grows a third role must not accidentally grant it here.
    role: role === "admin" ? "admin" : ("employee" satisfies Role),
  };
}

function parseSession(payload: unknown): Session | null {
  if (!isRecord(payload)) return null;

  const user = parseUser(payload.user);
  if (!user) return null;

  const session = isRecord(payload.session) ? payload.session : null;

  return {
    user,
    csrfToken:
      typeof payload.csrfToken === "string" ? payload.csrfToken : csrfToken() || null,
    expiresAt:
      session && typeof session.expiresAt === "string" ? session.expiresAt : null,
  };
}

/* ------------------------------------------------------------------- calls */

/**
 * Who is signed in, or null.
 *
 * Answers 200 either way, so "not signed in" is an ordinary outcome rather than
 * an error the console fills up with on every load.
 */
export async function fetchSession(): Promise<Session | null> {
  return parseSession(await request("/me"));
}

export async function fetchPolicy(): Promise<AuthPolicy> {
  const payload = await request("/policy");

  const domains =
    isRecord(payload) && Array.isArray(payload.allowedEmailDomains)
      ? payload.allowedEmailDomains.filter(
          (domain): domain is string => typeof domain === "string",
        )
      : [];

  return {
    allowedEmailDomains: domains,
    // Trust the server's own answer when it gave one, and fall back to the
    // only thing that can be inferred: no domains means no signups.
    signupOpen:
      isRecord(payload) && typeof payload.signupOpen === "boolean"
        ? payload.signupOpen
        : domains.length > 0,
    passwordMinLength:
      isRecord(payload) && typeof payload.passwordMinLength === "number"
        ? payload.passwordMinLength
        : 12,
    passwordMaxLength:
      isRecord(payload) && typeof payload.passwordMaxLength === "number"
        ? payload.passwordMaxLength
        : 128,
  };
}

export async function logIn(email: string, password: string): Promise<Session> {
  const session = parseSession(await request("/login", { body: { email, password } }));
  if (!session) {
    throw new AuthApiError(
      { code: "invalid_response", message: "The server returned an unreadable sign-in." },
      500,
    );
  }
  return session;
}

/** Creates an account. Answers the same way whether or not the address is new. */
export async function signUp(input: {
  email: string;
  password: string;
  fullName: string;
}): Promise<Session> {
  const session = parseSession(await request("/signup", { body: input }));
  if (!session) {
    throw new AuthApiError(
      {
        code: "invalid_response",
        message: "The server returned an unreadable sign-up.",
      },
      500,
    );
  }
  return session;
}

/** Ends this session. Never throws: failing to sign out is worse than the
 *  server not hearing about it, and the cookies are cleared either way. */
export async function logOut(): Promise<void> {
  try {
    await request("/logout", { method: "POST" });
  } catch {
    // Nothing to do. The caller drops its session state regardless.
  }
}

export async function logOutEverywhere(): Promise<void> {
  await request("/logout-all", { method: "POST" });
}

export async function changePassword(
  currentPassword: string,
  newPassword: string,
): Promise<void> {
  await request("/change-password", { body: { currentPassword, newPassword } });
}
