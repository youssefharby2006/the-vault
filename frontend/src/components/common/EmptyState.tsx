/**
 * The Vault | Empty state
 * -----------------------------------------------------------------------------
 * An empty screen is an invitation to act, so this component requires an action
 * rather than accepting one optionally. Illustration is deliberately absent:
 * the mark plus one clear sentence outperforms a decorative graphic in an
 * enterprise tool people use twenty times a day.
 */

import * as React from "react";

import type { LucideIcon } from "lucide-react";

import { cn } from "@/lib/utils";

interface EmptyStateProps {
  icon?: LucideIcon;
  title: string;
  /** What to do next, in the imperative. Not an apology. */
  description: string;
  action?: React.ReactNode;
  className?: string;
}

export function EmptyState({
  icon: Icon,
  title,
  description,
  action,
  className,
}: EmptyStateProps) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-4 px-6 py-16 text-center",
        className,
      )}
    >
      {Icon ? (
        <span className="grid size-11 place-items-center rounded-xl border border-border bg-surface-raised">
          <Icon className="size-5 text-tertiary" />
        </span>
      ) : null}
      <div className="flex flex-col gap-1.5">
        <h3 className="text-h3 text-primary">{title}</h3>
        <p className="text-secondary mx-auto max-w-sm text-sm">{description}</p>
      </div>
      {action}
    </div>
  );
}
