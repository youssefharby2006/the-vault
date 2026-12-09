/**
 * The Vault | Labelled form field
 * -----------------------------------------------------------------------------
 * A label, an input, and the one message that says what is wrong with it.
 *
 * The accessibility here is not decoration. `aria-invalid` is what makes the
 * input's error styling fire (see inputVariants), `aria-describedby` is what
 * makes a screen reader read the error when focus lands on the field, and
 * `role="alert"` on the message is what makes it announced when it appears
 * without focus moving. A form that validates silently for some of its users
 * has not been validated.
 */

import * as React from "react";

import { Input, type InputProps } from "@/components/ui/input";
import { cn } from "@/lib/utils";

interface FormFieldProps extends Omit<InputProps, "id"> {
  id: string;
  label: string;
  /** Shown under the input when there is no error. Never both at once. */
  hint?: React.ReactNode;
  error?: string | null;
  /** Rendered to the right of the label. For a "Forgot?" link. */
  action?: React.ReactNode;
}

export function FormField({
  id,
  label,
  hint,
  error,
  action,
  className,
  ...props
}: FormFieldProps) {
  const errorId = `${id}-error`;
  const hintId = `${id}-hint`;
  const showHint = Boolean(hint) && !error;

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-baseline justify-between gap-2">
        <label htmlFor={id} className="text-primary text-sm font-medium">
          {label}
        </label>
        {action}
      </div>

      <Input
        id={id}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? errorId : showHint ? hintId : undefined}
        className={className}
        {...props}
      />

      {error ? (
        <p id={errorId} role="alert" className="text-stop text-caption">
          {error}
        </p>
      ) : showHint ? (
        <p id={hintId} className={cn("text-tertiary text-caption")}>
          {hint}
        </p>
      ) : null}
    </div>
  );
}
