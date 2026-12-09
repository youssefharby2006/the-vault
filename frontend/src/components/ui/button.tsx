import * as React from "react";
import { Slot } from "@radix-ui/react-slot";

import { cn } from "@/lib/utils";
import { buttonVariants, type ButtonVariantProps } from "@/design/variants";

export interface ButtonProps
  extends React.ComponentProps<"button">,
    ButtonVariantProps {
  /** Renders the child element instead of a button, for links and menu items. */
  asChild?: boolean;
}

/**
 * The one button. Variants come from design/variants.ts so a styling change is
 * a single edit rather than a search across the codebase.
 */
export function Button({
  className,
  variant,
  size,
  asChild = false,
  ...props
}: ButtonProps) {
  const Comp = asChild ? Slot : "button";
  return (
    <Comp
      data-slot="button"
      className={cn(buttonVariants({ variant, size }), className)}
      {...props}
    />
  );
}

export { buttonVariants };
