/**
 * The Vault | Error state
 * -----------------------------------------------------------------------------
 * Errors say what happened and what to do. They do not apologise, they are
 * never vague, and they never blame the person. The technical detail is present
 * but folded away, because a consultant on a call needs the one-line version
 * and an engineer later needs the rest.
 */

import { AlertTriangle, RotateCw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

interface ErrorStateProps {
  title?: string;
  /** Plain language, and always includes the next step. */
  description?: string;
  detail?: string;
  onRetry?: () => void;
  className?: string;
}

export function ErrorState({
  title = "That request did not complete",
  description = "Nothing was changed. Try again, and if it keeps happening send the detail below to the team.",
  detail,
  onRetry,
  className,
}: ErrorStateProps) {
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-col items-start gap-3 rounded-lg border p-4",
        "surface-withheld",
        className,
      )}
    >
      <div className="flex items-start gap-2.5">
        <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warn" />
        <div className="flex flex-col gap-1">
          <p className="text-primary text-sm font-medium">{title}</p>
          <p className="text-secondary text-sm">{description}</p>
        </div>
      </div>

      {detail ? (
        <details className="w-full">
          <summary className="text-tertiary cursor-pointer text-caption select-none hover:text-secondary">
            Technical detail
          </summary>
          <pre className="mt-2 overflow-x-auto rounded-md bg-surface-inset p-2.5 font-mono text-[11px] text-tertiary">
            {detail}
          </pre>
        </details>
      ) : null}

      {onRetry ? (
        <Button variant="secondary" size="sm" onClick={onRetry}>
          <RotateCw />
          Try again
        </Button>
      ) : null}
    </div>
  );
}
