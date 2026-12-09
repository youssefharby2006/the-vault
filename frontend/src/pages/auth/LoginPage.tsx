/**
 * The Vault | Sign in
 * -----------------------------------------------------------------------------
 * The form validates on blur and on submit, never on every keystroke. Telling
 * someone their email is invalid while they are halfway through typing it is
 * the single most common way a login form becomes unpleasant.
 *
 * The server's refusal is deliberately vague ("that email and password do not
 * match an account") and this page passes it through unchanged. Softening it
 * into "we could not find that account" would undo the enumeration resistance
 * the server went to some trouble to have.
 */

import * as React from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";

import { AuthLayout, FormBanner, FormField, PasswordField } from "@/components/auth";
import { Button } from "@/components/ui/button";
import { useAuth, useDocumentTitle } from "@/hooks";
import { AuthApiError, checkEmail, normaliseEmail } from "@/lib/auth";
import {
  HOME_PATH,
  SIGNUP_PATH,
} from "@/navigation/nav.config";

export function LoginPage() {
  useDocumentTitle("Sign in");

  const { logIn, policy } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();

  const routerState = location.state as {
    from?: unknown;
    notice?: unknown;
  } | null;

  // Where they were headed before being stopped. Only a path is accepted: a
  // full URL here would turn the login form into an open redirect.
  const destination = safeDestination(routerState?.from);

  // Left behind by the page that sent them here, which today is only the
  // password reset. Router state rather than a query string, so it cannot be
  // put there by a link somebody else wrote.
  const notice = typeof routerState?.notice === "string" ? routerState.notice : null;

  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [emailError, setEmailError] = React.useState<string | null>(null);
  const [banner, setBanner] = React.useState<React.ReactNode>(null);
  const [submitting, setSubmitting] = React.useState(false);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setBanner(null);

    const problem = checkEmail(email);
    setEmailError(problem);
    if (problem) return;

    if (!password) {
      setBanner("Enter your password.");
      return;
    }

    setSubmitting(true);
    try {
      await logIn(normaliseEmail(email), password);
      void navigate(destination, { replace: true });
    } catch (error) {
      setBanner(describe(error));
      // Never keep it. A failed attempt leaving the password in the field is
      // how it ends up submitted again by a browser restoring the form.
      setPassword("");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthLayout
      title="Sign in"
      description="Use the company email address you registered with."
      footer={
        policy?.signupOpen === false ? (
          <span className="text-tertiary">
            Accounts are created by an administrator on this deployment.
          </span>
        ) : (
          <>
            No account yet?{" "}
            <Link
              to={SIGNUP_PATH}
              className="text-link font-medium underline-offset-4 hover:underline"
            >
              Create one
            </Link>
          </>
        )
      }
    >
      <form
        onSubmit={(event) => {
          // The handler is async; the attribute wants void. Voided here
          // rather than made sync, because every failure it can have is
          // already caught inside it.
          void handleSubmit(event);
        }} noValidate className="flex flex-col gap-4">
        {/* An error about this attempt outranks a notice about the last one. */}
        {banner ? (
          <FormBanner>{banner}</FormBanner>
        ) : notice ? (
          <FormBanner tone="success">{notice}</FormBanner>
        ) : null}

        <FormField
          id="email"
          label="Work email"
          type="email"
          inputMode="email"
          autoComplete="username"
          autoFocus
          value={email}
          error={emailError}
          disabled={submitting}
          onChange={(event) => {
            setEmail(event.target.value);
            // Clear as they correct it. Leaving a stale error under a field
            // someone is actively fixing reads as the form being broken.
            if (emailError) setEmailError(null);
          }}
          onBlur={() => {
            if (email) setEmailError(checkEmail(email));
          }}
        />

        <PasswordField
          id="password"
          label="Password"
          value={password}
          onChange={setPassword}
          disabled={submitting}
          autoComplete="current-password"
          action={
            <span className="text-tertiary text-caption">
              Forgotten? Ask an administrator
            </span>
          }
        />

        <Button type="submit" variant="primary" size="lg" disabled={submitting}>
          {submitting ? "Signing in" : "Sign in"}
        </Button>
      </form>
    </AuthLayout>
  );
}

/**
 * Turns a failure into something a person can act on.
 *
 * The server never says whether an address has an account, so there is
 * deliberately nothing here that branches on one: every refusal reads the same
 * to somebody guessing at a colleague's address.
 */
function describe(error: unknown): React.ReactNode {
  if (!(error instanceof AuthApiError)) {
    return "Something went wrong signing you in. Try again.";
  }
  return error.message;
}

/**
 * Only a same-origin path is accepted as a post-sign-in destination.
 *
 * Anything else, including a protocol-relative "//evil.example.com", falls back
 * to home. This is the check that keeps a login form from being a redirector
 * someone can put in a phishing email.
 */
function safeDestination(value: unknown): string {
  if (typeof value !== "string") return HOME_PATH;
  if (!value.startsWith("/") || value.startsWith("//")) return HOME_PATH;
  return value;
}
