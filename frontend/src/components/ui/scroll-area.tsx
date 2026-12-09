import * as React from "react";

import * as ScrollAreaPrimitive from "@radix-ui/react-scroll-area";

import { cn } from "@/lib/utils";

export function ScrollArea({
  className,
  children,
  ...props
}: React.ComponentProps<typeof ScrollAreaPrimitive.Root>) {
  return (
    <ScrollAreaPrimitive.Root
      data-slot="scroll-area"
      className={cn("relative overflow-hidden", className)}
      {...props}
    >
      {/* [&>div]:!block is not cosmetic. Radix renders an inner wrapper with
          `display: table; min-width: 100%`, which sizes itself to its widest
          child, so one long line makes every row in the list wider than the
          panel. Anything pinned to the right edge of a row then sits outside
          the visible area, and `truncate` never fires because there is no
          constrained width to truncate against. Forcing block makes the
          wrapper take the viewport's width, which is what vertical scrolling
          wants. */}
      <ScrollAreaPrimitive.Viewport className="size-full rounded-[inherit] [&>div]:!block focus-visible:outline-none">
        {children}
      </ScrollAreaPrimitive.Viewport>
      <ScrollBar />
      <ScrollAreaPrimitive.Corner />
    </ScrollAreaPrimitive.Root>
  );
}

function ScrollBar({
  className,
  orientation = "vertical",
  ...props
}: React.ComponentProps<typeof ScrollAreaPrimitive.ScrollAreaScrollbar>) {
  return (
    <ScrollAreaPrimitive.ScrollAreaScrollbar
      orientation={orientation}
      className={cn(
        "flex touch-none select-none transition-colors",
        orientation === "vertical" && "h-full w-2.5 border-l border-l-transparent p-[3px]",
        orientation === "horizontal" && "h-2.5 flex-col border-t border-t-transparent p-[3px]",
        className,
      )}
      {...props}
    >
      <ScrollAreaPrimitive.ScrollAreaThumb className="relative flex-1 rounded-full bg-border-strong" />
    </ScrollAreaPrimitive.ScrollAreaScrollbar>
  );
}

export { ScrollBar };
