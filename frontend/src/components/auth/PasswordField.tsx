/**
 * The Vault | Password input
 * -----------------------------------------------------------------------------
 * A FormField with a reveal toggle and, optionally, a strength meter.
 *
 * The reveal toggle is a security feature, not a convenience: without it people
 * choose shorter passwords they can type without mistakes. It announces its own
 * state, and it never persists across a re-render of the page.
 *
 * The meter is advisory and says so. What actually decides whether a password
 * is accepted is `checkPassword`, and a full bar next to a rejected password
 * would be a worse lie than no bar at all, so the two are wired to the same
 * module.
 */

import * as React from "react";
import { Eye, EyeOff } from "lucide-react";

import { FormField } from "./FormField";
import { PASSWORD_MIN_LENGTH, STRENGTH_LABELS, passwordStrength } from "@/lib/auth";
import { cn } from "@/lib/utils";

interface PasswordFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  onBlur?: () => void;
  error?: string | null;
  hint?: React.ReactNode;
  /** Only on the fields where a password is being chosen, never on sign-in. */
  showStrength?: boolean;
  /** current-password on sign-in, new-password when choosing one. Password
   *  managers use this to decide whether to offer to save. */
  autoComplete?: "current-password" | "new-password";
  autoFocus?: boolean;
  disabled?: boolean;
  action?: React.ReactNode;
}

export function PasswordField({
  id,
  label,
  value,
  onChange,
  onBlur,
  error,
  hint,
  showStrength = false,
  autoComplete = "current-password",
  autoFocus,
  disabled,
  action,
}: PasswordFieldProps) {
  const [revealed, setRevealed] = React.useState(false);
  const Icon = revealed ? EyeOff : Eye;

  return (
    <div className="flex flex-col gap-1.5">
      <div className="relative">
        <FormField
          id={id}
          label={label}
          type={revealed ? "text" : "password"}
          value={value}
          onChange={(event) => {
            onChange(event.target.value);
          }}
          onBlur={onBlur}
          error={error}
          hint={hint}
          action={action}
          autoComplete={autoComplete}
          autoFocus={autoFocus}
          disabled={disabled}
          // Room for the toggle, so a long password does not run underneath it.
          className="pr-10"
          spellCheck={false}
          maxLength={128}
        />

        <button
          type="button"
          // Sits over the input, below the label row and above any message.
          className={cn(
            "absolute top-[1.9rem] right-1 grid size-8 place-items-center rounded-md",
            "text-tertiary transition-colors duration-[120ms] hover:text-primary",
            "focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
          )}
          onClick={() => {
            setRevealed((previous) => !previous);
          }}
          // Not in the tab order: it sits between the password field and the
          // submit button, and stopping there on the way to signing in is a
          // small tax paid by everyone to help a few.
          tabIndex={-1}
          aria-label={revealed ? "Hide password" : "Show password"}
          aria-pressed={revealed}
          disabled={disabled}
        >
          <Icon className="size-4" />
        </button>
      </div>

      {showStrength ? <StrengthMeter value={value} /> : null}
    </div>
  );
}

/**
 * Four segments, filled to the score. Colour carries the same information as
 * the label beside it, never on its own, because a meter that only speaks in
 * red and green does not speak to everyone.
 */
function StrengthMeter({ value }: { value: string }) {
  if (!value) return null;

  const score = passwordStrength(value);
  const label = STRENGTH_LABELS[score] ?? STRENGTH_LABELS[0];

  const tone =
    score >= 4
      ? "bg-ok"
      : score >= 3
        ? "bg-internal"
        : score >= 2
          ? "bg-warn"
          : "bg-stop";

  return (
    <div className="flex flex-col gap-1">
      <div className="flex gap-1" aria-hidden>
        {[1, 2, 3, 4].map((step) => (
          <span
            key={step}
            className={cn(
              "h-1 flex-1 rounded-full transition-colors duration-[180ms]",
              step <= score ? tone : "bg-border",
            )}
          />
        ))}
      </div>
      <p className="text-tertiary text-caption" aria-live="polite">
        {value.length < PASSWORD_MIN_LENGTH
          ? `${String(PASSWORD_MIN_LENGTH - value.length)} more characters needed`
          : `Strength: ${label}`}
      </p>
    </div>
  );
}
