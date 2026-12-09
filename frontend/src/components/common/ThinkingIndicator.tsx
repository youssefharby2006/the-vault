/**
 * The Vault | Retrieval indicator
 * -----------------------------------------------------------------------------
 * Shown while a question is in flight. Two decisions worth stating:
 *
 * 1. It names the stage rather than showing three bouncing dots. On a fifteen
 *    second p95 budget, "searching internal knowledge" is reassurance and
 *    "..." is anxiety.
 * 2. The glyph is the brand aperture, breathing. It reuses the mark rather
 *    than introducing a spinner, so waiting still looks like this product.
 */

import { VaultMark } from "@/assets/brand/VaultMark";
import { cn } from "@/lib/utils";

interface ThinkingIndicatorProps {
  /** The stage in progress, in plain words. */
  stage?: string;
  className?: string;
}

export function ThinkingIndicator({
  stage = "Searching internal knowledge",
  className,
}: ThinkingIndicatorProps) {
  return (
    <div
      role="status"
      aria-live="polite"
      className={cn("flex items-center gap-2.5", className)}
    >
      <VaultMark size={18} className="text-accent animate-thinking" />
      <span className="text-tertiary text-sm">{stage}</span>
    </div>
  );
}
