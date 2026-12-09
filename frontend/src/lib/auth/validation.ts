/**
 * The Vault | Sign-in form rules
 * -----------------------------------------------------------------------------
 * A mirror of `backend/src/auth/validation.py`, which is the authority. This
 * copy exists so a person is told about a typo while they are still looking at
 * the field, rather than after a round trip. It decides nothing: everything
 * here is checked again on the server, because a rule enforced only in a
 * browser is not enforced.
 *
 * Change one file, change the other. The Python side names this one in its
 * header for the same reason.
 *
 * The permitted email domains are deliberately NOT here. They come from
 * `/api/auth/policy` at runtime, so changing them is a configuration change
 * rather than a front-end rebuild.
 */

/** Same subset as the server. Not RFC 5322: that grammar admits addresses no
 *  company mail system issues, and admitting them buys a class of parsing bug. */
export const EMAIL_PATTERN =
  /^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$/;

export const EMAIL_MAX_LENGTH = 254;
export const EMAIL_LOCAL_MAX_LENGTH = 64;

export const NAME_MIN_LENGTH = 2;
export const NAME_MAX_LENGTH = 80;
/** Control characters, angle brackets, quotes and backslashes. This value is
 *  rendered in a page and put in a mail header, and a newline in a mail header
 *  is header injection. Matching control characters is the whole point of the
 *  rule, so the lint that warns about them is exactly backwards here. */
// eslint-disable-next-line no-control-regex
export const NAME_FORBIDDEN = /[\u0000-\u001f\u007f<>"\\]/;

export const PASSWORD_MIN_LENGTH = 12;
export const PASSWORD_MAX_LENGTH = 128;

export const PASSWORD_LOWER = /[a-z]/;
export const PASSWORD_UPPER = /[A-Z]/;
export const PASSWORD_DIGIT = /[0-9]/;
export const PASSWORD_SYMBOL = /[^A-Za-z0-9]/;

/** Passwords that pass every rule above and are still the first thing tried. */
const PASSWORD_BLOCKLIST = new Set([
  "password1234",
  "passw0rd1234",
  "qwertyuiop12",
  "administrator",
  "letmein12345",
  "welcome12345",
  "changeme1234",
  "iloveyou1234",
  "abcd1234efgh",
  "thevault1234",
]);

/** A message to show under the field, or null when the value is fine. */
export type FieldError = string | null;

export function normaliseEmail(raw: string): string {
  return raw.trim().toLowerCase();
}

/**
 * Checks the shape of an address. Domain policy is a separate question, asked
 * by `checkEmailDomain` once the server has said which domains it accepts.
 */
export function checkEmail(raw: string): FieldError {
  const email = normaliseEmail(raw);

  if (!email) return "Enter your work email address.";
  if (email.length > EMAIL_MAX_LENGTH) return "That email address is too long.";
  if (!EMAIL_PATTERN.test(email)) return "That does not look like an email address.";

  const localPart = email.slice(0, email.lastIndexOf("@"));
  if (localPart.length > EMAIL_LOCAL_MAX_LENGTH) return "That email address is too long.";

  return null;
}

/** The allowlist entry that admits every address, as the server spells it. */
export const ANY_DOMAIN = "*";

/**
 * Checks the address against the domains this deployment permits.
 *
 * An empty list means the server has not been told which domains are the
 * company's, and it will refuse every signup. Saying so here is kinder than
 * letting someone fill in a form that cannot succeed.
 */
export function checkEmailDomain(
  raw: string,
  allowedDomains: readonly string[] | null,
): FieldError {
  if (allowedDomains === null) {
    // The policy has not arrived. Saying signups are shut would be asserting a
    // fact we do not have: a page opened while the server was still starting
    // told people accounts were closed when they were open all along. Silence
    // is right here, because the server checks the domain again anyway and is
    // the one that decides.
    return null;
  }

  if (allowedDomains.length === 0) {
    return "Accounts are not open on this deployment. Ask an administrator to configure the permitted email domains.";
  }

  // "*" is the server's way of saying any address will do.
  if (allowedDomains.includes(ANY_DOMAIN)) {
    return null;
  }

  const email = normaliseEmail(raw);
  const domain = email.slice(email.lastIndexOf("@") + 1);

  if (!allowedDomains.includes(domain)) {
    return `Use your company email address. Permitted domains: ${allowedDomains.join(", ")}.`;
  }

  return null;
}

export function normaliseName(raw: string): string {
  return raw.normalize("NFC").trim().replace(/\s+/g, " ");
}

export function checkName(raw: string): FieldError {
  const name = normaliseName(raw);

  if (name.length < NAME_MIN_LENGTH) return "Enter your full name.";
  if (name.length > NAME_MAX_LENGTH)
    return `Keep your name under ${String(NAME_MAX_LENGTH)} characters.`;
  if (NAME_FORBIDDEN.test(name)) return "Your name contains characters we cannot store.";

  return null;
}

/**
 * Checks a new password. `email` is optional and only used for the one rule
 * that needs it, which catches the most common bad choice there is.
 */
export function checkPassword(raw: string, email?: string): FieldError {
  if (!raw) return "Choose a password.";
  if (raw.length < PASSWORD_MIN_LENGTH)
    return `Use at least ${String(PASSWORD_MIN_LENGTH)} characters.`;
  if (raw.length > PASSWORD_MAX_LENGTH)
    return `Keep it under ${String(PASSWORD_MAX_LENGTH)} characters.`;
  if (!PASSWORD_LOWER.test(raw)) return "Include a lower-case letter.";
  if (!PASSWORD_UPPER.test(raw)) return "Include a capital letter.";
  if (!PASSWORD_DIGIT.test(raw)) return "Include a number.";

  const folded = raw.trim().toLowerCase();
  if (PASSWORD_BLOCKLIST.has(folded)) return "That password is too easy to guess.";

  if (email) {
    const localPart = normaliseEmail(email).slice(0, email.lastIndexOf("@"));
    if (localPart.length >= 4 && folded.includes(localPart)) {
      return "Do not use your email address in your password.";
    }
  }

  return null;
}

/** Confirmation fields exist to catch a typo, so they only ever say that. */
export function checkPasswordsMatch(password: string, confirmation: string): FieldError {
  if (!confirmation) return "Type your password again.";
  if (password !== confirmation) return "Those passwords do not match.";
  return null;
}

/**
 * A 0 to 4 score for the meter. Advisory: `checkPassword` decides whether a
 * password is acceptable, and this never overrules it. The same computation
 * lives in `password_strength` on the server.
 */
export function passwordStrength(raw: string): number {
  if (raw.length < PASSWORD_MIN_LENGTH) return 0;

  let score = 1;
  if (raw.length >= 16) score += 1;
  if (PASSWORD_SYMBOL.test(raw)) score += 1;

  const classes = [PASSWORD_LOWER, PASSWORD_UPPER, PASSWORD_DIGIT].filter((pattern) =>
    pattern.test(raw),
  ).length;
  if (classes === 3 && raw.length >= 14) score += 1;

  return Math.min(score, 4);
}

export const STRENGTH_LABELS = ["Too short", "Weak", "Fair", "Good", "Strong"] as const;
