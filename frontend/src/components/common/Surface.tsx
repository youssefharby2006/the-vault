import * as React from "react";

import { cn } from "@/lib/utils";
import { surfaceVariants, type SurfaceVariantProps } from "@/design/variants";

export interface SurfaceProps
  extends React.ComponentProps<"div">,
    SurfaceVariantProps {}

/**
 * The generic panel. Used instead of a shadcn Card, because Card's fixed
 * header/content/footer slots do not fit an answer panel, a citation row and a
 * metric tile equally well, and three near-identical Cards is worse than one
 * Surface with variants.
 */
export function Surface({
  className,
  elevation,
  bordered,
  radius,
  interactive,
  ...props
}: SurfaceProps) {
  return (
    <div
      data-slot="surface"
      className={cn(
        surfaceVariants({ elevation, bordered, radius, interactive }),
        className,
      )}
      {...props}
    />
  );
}
