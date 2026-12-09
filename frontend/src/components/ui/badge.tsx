import * as React from "react";
import { Slot } from "@radix-ui/react-slot";

import { cn } from "@/lib/utils";
import { badgeVariants, type BadgeVariantProps } from "@/design/variants";

export interface BadgeProps
  extends React.ComponentProps<"span">,
    BadgeVariantProps {
  asChild?: boolean;
}

export function Badge({
  className,
  tone,
  size,
  asChild = false,
  ...props
}: BadgeProps) {
  const Comp = asChild ? Slot : "span";
  return (
    <Comp
      data-slot="badge"
      className={cn(badgeVariants({ tone, size }), className)}
      {...props}
    />
  );
}

export { badgeVariants };
