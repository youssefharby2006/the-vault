/**
 * The Vault | Page header
 * -----------------------------------------------------------------------------
 * The one way a page introduces itself. Every page uses this rather than
 * hand-rolling a heading, which is what keeps vertical rhythm consistent
 * across a product built by three developers in parallel.
 */

import * as React from "react";

import { cn } from "@/lib/utils";

interface PageHeaderProps {
  /** Mono micro-label. Names the section, never decorates. */
  eyebrow?: string;
  title: string;
  description?: string;
  actions?: React.ReactNode;
  className?: string;
}

export function PageHeader({
  eyebrow,
  title,
  description,
  actions,
  className,
}: PageHeaderProps) {
  return (
    <div
      className={cn(
        "flex flex-col gap-4 pb-6 sm:flex-row sm:items-end sm:justify-between",
        className,
      )}
    >
      <div className="flex min-w-0 flex-col gap-2">
        {eyebrow ? <span className="eyebrow">{eyebrow}</span> : null}
        <h2 className="text-h1 text-primary">{title}</h2>
        {description ? (
          <p className="text-secondary max-w-reading text-base">{description}</p>
        ) : null}
      </div>
      {actions ? (
        <div className="flex shrink-0 items-center gap-2">{actions}</div>
      ) : null}
    </div>
  );
}
