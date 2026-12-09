import * as React from "react";

import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X } from "lucide-react";

import { cn } from "@/lib/utils";

/** Slide-over panel. On mobile this is how navigation appears. */
export const Sheet = DialogPrimitive.Root;
export const SheetTrigger = DialogPrimitive.Trigger;
export const SheetClose = DialogPrimitive.Close;
export const SheetTitle = DialogPrimitive.Title;
export const SheetDescription = DialogPrimitive.Description;

export function SheetContent({
  className,
  children,
  side = "left",
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content> & {
  side?: "left" | "right";
}) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay
        className={cn(
          "fixed inset-0 z-[50] bg-black/60 backdrop-blur-sm",
          "data-[state=open]:animate-fade-in",
        )}
      />
      <DialogPrimitive.Content
        data-slot="sheet-content"
        className={cn(
          "fixed inset-y-0 z-[60] flex w-[280px] max-w-[85vw] flex-col",
          "border-border bg-surface shadow-overlay",
          "transition-transform duration-[240ms] ease-out",
          side === "left"
            ? "left-0 border-r data-[state=closed]:-translate-x-full"
            : "right-0 border-l data-[state=closed]:translate-x-full",
          className,
        )}
        {...props}
      >
        {children}
        <DialogPrimitive.Close
          aria-label="Close navigation"
          className={cn(
            "absolute top-3 right-3 grid size-7 place-items-center rounded-md",
            "text-tertiary hover:bg-surface-hover hover:text-primary",
            "focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
          )}
        >
          <X className="size-4" />
        </DialogPrimitive.Close>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}
