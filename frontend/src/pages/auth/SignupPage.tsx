/**
 * The Vault | Create an account
 * -----------------------------------------------------------------------------
 * Company addresses only. The permitted domains come from `/api/auth/policy`
 * rather than the bundle, so adding one is a configuration change and the hint
 * under the field is never out of date.
 *
 * The success state is a screen, not a toast. Nothing has happened yet from the
 * person's point of view: the account exists but cannot be used until they open
 * their email, and a message that disappears after four seconds is not how you
 * say that.
 */

import * as React from "react";
import { Link, useNavigate } from "react-router-dom";

import { AuthLayout, FormBanner, FormField, PasswordField } from "@/components/auth";
import { Button } from "@/components/ui/button";
import { useAuth, useDocumentTitle } from "@/hooks";
import {
  AuthApiError,
  checkEmail,
  ANY_DOMAIN,
  checkEmailDomain,
  checkName,
  checkPassword,
  checkPasswordsMatch,
  normaliseEmail,
  normaliseName,
  type FieldError,
} from "@/lib/auth";
import { HOME_PATH, LOGIN_PATH } from "@/navigation/nav.config";

type Field = "fullName" | "email" | "password" | "confirmPassword";
type Errors = Record<Field, FieldError>;

const NO_ERRORS: Errors = {
  fullName: null,
  email: null,
  password: null,
  confirmPassword: null,
};

export function SignupPage() {
  useDocumentTitle("Create an account");

  const { policy, signUp } = useAuth();
  const navigate = useNavigate();
  // Null until the policy has been fetched. Kept distinct from an empty list,
  // because "we have not asked yet" and "the server permits no domains" are
  // different facts and only one of them is grounds for telling somebody that
  // signups are shut.
  const allowedDomains = policy?.allowedEmailDomains ?? null;

  const [values, setValues] = React.useState({
    fullName: "",
    email: "",
    password: "",
    confirmPassword: "",
  });
  const [errors, setErrors] = React.useState<Errors>(NO_ERRORS);
  const [banner, setBanner] = React.useState<string | null>(null);
  const [submitting, setSubmitting] = React.useState(false);

  function set(field: Field, value: string) {
    setValues((previous) => ({ ...previous, [field]: value }));
    if (errors[field]) setErrors((previous) => ({ ...previous, [field]: null }));
  }

  /** One rule per field, in one place, so blur and submit cannot disagree. */
  function validate(field: Field, current = values): FieldError {
    switch (field) {
      case "fullName":
        return checkName(current.fullName);
      case "email":
        // Shape first, then policy. "That is not an email address" is more
        // useful than "use your company address" when the value is "asdf".
        return (
          checkEmail(current.email) ??
          checkEmailDomain(current.email, allowedDomains)
        );
      case "password":
        return checkPassword(current.password, current.email);
      case "confirmPassword":
        return checkPasswordsMatch(current.password, current.confirmPassword);
    }
  }

  function validateOnBlur(field: Field) {
    // Only once there is something to judge. Blurring an empty field the
    // person has not filled in yet should not accuse them of anything.
    if (!values[field]) return;
    setErrors((previous) => ({ ...previous, [field]: validate(field) }));
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setBanner(null);

    const found: Errors = {
      fullName: validate("fullName"),
      email: validate("email"),
      password: validate("password"),
      confirmPassword: validate("confirmPassword"),
    };
    setErrors(found);
    if (Object.values(found).some(Boolean)) return;

    setSubmitting(true);
    try {
      await signUp({
        email: normaliseEmail(values.email),
        password: values.password,
        fullName: normaliseName(values.fullName),
      });
      // The server signed them in, so there is nothing to acknowledge.
      void navigate(HOME_PATH, { replace: true });
    } catch (error) {
      if (error instanceof AuthApiError && error.field) {
        // The server disagreed about one field. Put it where the browser
        // would have put it, so the two never contradict each other visibly.
        setErrors((previous) => ({
          ...previous,
          [error.field as Field]: error.message,
        }));
      } else {
        setBanner(
          error instanceof AuthApiError
            ? error.message
            : "Something went wrong creating your account. Try again.",
        );
      }
    } finally {
      setSubmitting(false);
    }
  }

  if (policy && !policy.signupOpen) return <SignupClosed />;

  return (
    <AuthLayout
      title="Create your account"
      description="Accounts are for company staff. Use your work email address."
      footer={
        <>
          Already have an account?{" "}
          <Link
            to={LOGIN_PATH}
            className="text-link font-medium underline-offset-4 hover:underline"
          >
            Sign in
          </Link>
        </>
      }
    >
      <form
        onSubmit={(event) => {
          // The handler is async; the attribute wants void. Voided here
          // rather than made sync, because every failure it can have is
          // already caught inside it.
          void handleSubmit(event);
        }} noValidate className="flex flex-col gap-4">
        {banner ? <FormBanner>{banner}</FormBanner> : null}

        <FormField
          id="fullName"
          label="Full name"
          autoComplete="name"
          autoFocus
          maxLength={80}
          value={values.fullName}
          error={errors.fullName}
          disabled={submitting}
          onChange={(event) => {
            set("fullName", event.target.value);
          }}
          onBlur={() => {
            validateOnBlur("fullName");
          }}
        />

        <FormField
          id="email"
          label="Work email"
          type="email"
          inputMode="email"
          autoComplete="username"
          maxLength={254}
          value={values.email}
          error={errors.email}
          disabled={submitting}
          hint={
            allowedDomains &&
            allowedDomains.length > 0 &&
            !allowedDomains.includes(ANY_DOMAIN)
              ? `Ending in ${allowedDomains.map((domain) => `@${domain}`).join(" or ")}`
              : undefined
          }
          onChange={(event) => {
            set("email", event.target.value);
          }}
          onBlur={() => {
            validateOnBlur("email");
          }}
        />

        <PasswordField
          id="password"
          label="Password"
          value={values.password}
          error={errors.password}
          disabled={submitting}
          autoComplete="new-password"
          showStrength
          hint="At least 12 characters, with a capital letter and a number."
          onChange={(value) => {
            set("password", value);
          }}
          onBlur={() => {
            validateOnBlur("password");
          }}
        />

        <PasswordField
          id="confirmPassword"
          label="Confirm password"
          value={values.confirmPassword}
          error={errors.confirmPassword}
          disabled={submitting}
          autoComplete="new-password"
          onChange={(value) => {
            set("confirmPassword", value);
          }}
          onBlur={() => {
            validateOnBlur("confirmPassword");
          }}
        />

        <Button type="submit" variant="primary" size="lg" disabled={submitting}>
          {submitting ? "Creating account" : "Create account"}
        </Button>
      </form>
    </AuthLayout>
  );
}

/** No permitted domains are configured, so no signup can succeed. Saying so
 *  beats a form that refuses every submission. */
function SignupClosed() {
  return (
    <AuthLayout
      title="Accounts are not open"
      description="This deployment does not have any permitted email domains configured, so accounts cannot be created here."
      footer={
        <Link
          to={LOGIN_PATH}
          className="text-link font-medium underline-offset-4 hover:underline"
        >
          Back to sign in
        </Link>
      }
    >
      <FormBanner tone="info">
        Ask whoever runs The Vault to set the permitted company email domains, or
        to create your account for you.
      </FormBanner>
    </AuthLayout>
  );
}
