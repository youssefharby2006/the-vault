import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

/** Standard shadcn/ui class merger. Used by every primitive. */
export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** Formats a 0 to 1 confidence as a percentage with no decimals. */
export function formatConfidence(value: number): string {
  return `${String(Math.round(Math.min(Math.max(value, 0), 1) * 100))}%`;
}

/** Formats milliseconds the way an engineer reads them, not a marketer. */
export function formatLatency(ms: number): string {
  return ms < 1000 ? `${String(Math.round(ms))}ms` : `${(ms / 1000).toFixed(1)}s`;
}

/** Joins a heading path into a breadcrumb for citation display. */
export function formatHeadingPath(path: readonly string[]): string {
  return path.join(" / ");
}

/** Platform-correct modifier symbol for keyboard hints. */
export function modifierKey(): "⌘" | "Ctrl" {
  if (typeof navigator === "undefined") return "Ctrl";
  return /Macintosh|Mac OS X|iPod|iPhone|iPad/.test(navigator.userAgent)
    ? "⌘"
    : "Ctrl";
}
