/**
 * The Vault | Page container
 * -----------------------------------------------------------------------------
 * Horizontal rhythm for page content. Three widths, each with a reason:
 *   reading  a cited answer, capped near 70 characters per line
 *   default  most pages, tables and lists included
 *   wide     the inventory and activity views, which are genuinely dense
 */

import * as React from "react";

import { cn } from "@/lib/utils";

const WIDTHS = {
  reading: "max-w-reading",
  default: "max-w-content",
  wide: "max-w-none",
} as const;

interface PageContainerProps extends React.ComponentProps<"div"> {
  width?: keyof typeof WIDTHS;
  /** Off for full-bleed surfaces such as the chat composer column. */
  padded?: boolean;
}

export function PageContainer({
  width = "default",
  padded = true,
  className,
  ...props
}: PageContainerProps) {
  return (
    <div
      className={cn(
        "mx-auto w-full",
        WIDTHS[width],
        padded && "px-4 py-6 sm:px-6 lg:px-8 lg:py-8",
        className,
      )}
      {...props}
    />
  );
}
