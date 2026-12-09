/**
 * The Vault | Authentication contracts
 * -----------------------------------------------------------------------------
 * The shapes the auth API speaks, parsed defensively at the boundary. Unknown
 * fields are ignored rather than fatal, so a server that starts sending more
 * does not break a client that has not been rebuilt.
 */

import type { Role, SessionUser } from "@/types/domain";

export type { Role, SessionUser };

/** What the server tells the sign-up form before it can be filled in. */
export interface AuthPolicy {
  /** Domains permitted to hold an account. Empty means signup is shut. */
  readonly allowedEmailDomains: readonly string[];
  readonly signupOpen: boolean;
  readonly passwordMinLength: number;
  readonly passwordMaxLength: number;
}

/**
 * A refusal the server is willing to explain.
 *
 * `field` is the important part: it lets a form put the message under the input
 * that caused it rather than in a banner nobody connects to anything.
 */
export interface AuthErrorBody {
  readonly code: string;
  readonly message: string;
  readonly field?: string;
}

export class AuthApiError extends Error {
  readonly code: string;
  readonly field?: string;
  readonly status: number;
  /** Seconds, from Retry-After. Present on a rate-limited refusal. */
  readonly retryAfter?: number;

  constructor(body: AuthErrorBody, status: number, retryAfter?: number) {
    super(body.message);
    this.name = "AuthApiError";
    this.code = body.code;
    this.field = body.field;
    this.status = status;
    this.retryAfter = retryAfter;
  }

  /** The session is gone or was never there. The caller should show sign-in. */
  get isUnauthenticated(): boolean {
    return this.status === 401 || this.code === "not_authenticated";
  }
}

/** Everything `/api/auth/me` and `/api/auth/login` agree on. */
export interface Session {
  readonly user: SessionUser;
  readonly csrfToken: string | null;
  readonly expiresAt: string | null;
}
