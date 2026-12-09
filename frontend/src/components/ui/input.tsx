import * as React from "react";

import { cn } from "@/lib/utils";
import { inputVariants, type InputVariantProps } from "@/design/variants";

export interface InputProps
  extends Omit<React.ComponentProps<"input">, "size">,
    InputVariantProps {}

export function Input({ className, size, type, ...props }: InputProps) {
  return (
    <input
      type={type}
      data-slot="input"
      className={cn(inputVariants({ size }), className)}
      {...props}
    />
  );
}
