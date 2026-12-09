import * as React from "react";

import { cn } from "@/lib/utils";

/**
 * Loading placeholder. A sweeping shimmer rather than a pulsing block: on a
 * dark surface a pulse reads as a fault, a sweep reads as work in progress.
 */
export function Skeleton({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="skeleton"
      aria-hidden
      className={cn(
        "rounded-md bg-surface-overlay shimmer",
        className,
      )}
      {...props}
    />
  );
}
