import * as React from "react";

import { cn } from "@/lib/utils";

/**
 * Auto-growing textarea. The question composer is the primary input of the
 * whole product, so it grows with content instead of scrolling inside a fixed
 * box, up to a cap after which it scrolls.
 */
export interface TextareaProps extends React.ComponentProps<"textarea"> {
  /** Maximum rendered height in pixels before internal scrolling begins. */
  maxHeight?: number;
}

export const Textarea = React.forwardRef<HTMLTextAreaElement, TextareaProps>(
  function Textarea({ className, maxHeight = 240, onChange, ...props }, ref) {
    const innerRef = React.useRef<HTMLTextAreaElement | null>(null);

    const resize = React.useCallback(() => {
      const el = innerRef.current;
      if (!el) return;
      el.style.height = "auto";
      el.style.height = `${String(Math.min(el.scrollHeight, maxHeight))}px`;
      el.style.overflowY = el.scrollHeight > maxHeight ? "auto" : "hidden";
    }, [maxHeight]);

    React.useLayoutEffect(resize, [resize, props.value]);

    return (
      <textarea
        ref={(node) => {
          innerRef.current = node;
          if (typeof ref === "function") ref(node);
          else if (ref) ref.current = node;
        }}
        data-slot="textarea"
        rows={1}
        onChange={(event) => {
          resize();
          onChange?.(event);
        }}
        className={cn(
          "w-full resize-none bg-transparent text-lg text-primary",
          "placeholder:text-tertiary focus-visible:outline-none",
          "field-sizing-content",
          className,
        )}
        {...props}
      />
    );
  },
);
