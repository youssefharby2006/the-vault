import * as React from "react";

import { cn } from "@/lib/utils";

/** Keyboard hint. Mono, tabular, quiet. */
export function Kbd({ className, ...props }: React.ComponentProps<"kbd">) {
  return (
    <kbd
      className={cn(
        "inline-flex h-5 min-w-5 items-center justify-center rounded-xs px-1.5",
        "border border-border bg-surface-inset",
        "font-mono text-[10px] font-medium text-tertiary",
        className,
      )}
      {...props}
    />
  );
}
