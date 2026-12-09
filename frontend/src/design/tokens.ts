/**
 * The Vault | Typed token mirror
 * -----------------------------------------------------------------------------
 * CSS is the source of truth (src/styles/tokens.css). This file exists only
 * for the cases where a value must be read from JavaScript: chart libraries,
 * canvas rendering, inline SVG, and the design-system reference page.
 *
 * Rule: every entry here resolves a CSS custom property at runtime via
 * `token()`. Nothing here duplicates a literal hex, so the two layers cannot
 * drift. The one exception is the layout numbers, which the media-query hooks
 * need as numbers before paint.
 */

/** Reads a CSS custom property off the document root. */
export function token(name: string, fallback = ""): string {
  if (typeof window === "undefined") return fallback;
  const value = window
    .getComputedStyle(document.documentElement)
    .getPropertyValue(name);
  return value.trim() || fallback;
}

/** Writes a CSS custom property. Use sparingly, prefer a token change. */
export function setToken(name: string, value: string): void {
  if (typeof document === "undefined") return;
  document.documentElement.style.setProperty(name, value);
}

/* -------------------------------------------------------------------- SCALES */
/* Names only. Values are resolved from CSS on demand. These arrays drive the
   design-system reference page and any programmatic palette. */

export const BRAND_STEPS = [
  50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950,
] as const;

export const SURFACE_TOKENS = [
  "--canvas",
  "--surface",
  "--surface-raised",
  "--surface-overlay",
  "--surface-inset",
] as const;

export const TEXT_TOKENS = [
  "--text-primary",
  "--text-secondary",
  "--text-tertiary",
  "--text-disabled",
] as const;

export const BORDER_TOKENS = [
  "--border-subtle",
  "--border",
  "--border-strong",
] as const;

export const STATUS_TOKENS = ["ok", "warn", "stop", "info"] as const;

export const PROVENANCE_TOKENS = [
  "internal",
  "external",
  "withheld",
  "contested",
] as const;

/* ------------------------------------------------------------------ TYPOGRAPHY */

/** The type scale, as the roles it is allowed to be used for. */
export const TYPE_SCALE = {
  "display-lg": { role: "Marketing and empty-state hero", cls: "text-display-lg" },
  display: { role: "Page hero on a landing surface", cls: "text-display" },
  h1: { role: "Page title", cls: "text-h1" },
  h2: { role: "Section title", cls: "text-h2" },
  h3: { role: "Card and panel title", cls: "text-h3" },
  lg: { role: "Answer body, long-form reading", cls: "text-lg" },
  base: { role: "Interface default", cls: "text-base" },
  sm: { role: "Dense tables, secondary metadata", cls: "text-sm" },
  caption: { role: "Timestamps, helper text", cls: "text-caption" },
  eyebrow: { role: "Section label, provenance label", cls: "text-eyebrow" },
} as const;

export type TypeScaleKey = keyof typeof TYPE_SCALE;

/* ---------------------------------------------------------------------- MOTION */

export const DURATION = {
  instant: 60,
  fast: 120,
  base: 180,
  slow: 240,
  deliberate: 420,
} as const;

export const EASING = {
  standard: "cubic-bezier(0.2, 0, 0, 1)",
  out: "cubic-bezier(0.16, 1, 0.3, 1)",
  inOut: "cubic-bezier(0.65, 0, 0.35, 1)",
  overshoot: "cubic-bezier(0.34, 1.4, 0.64, 1)",
} as const;

/* ---------------------------------------------------------------------- LAYOUT */
/* Numbers, because the responsive hooks need them before first paint.
   Keep in step with the component tokens in tokens.css. */

export const LAYOUT = {
  sidebarWidth: 260,
  sidebarWidthCollapsed: 56,
  topbarHeight: 52,
  composerMaxWidth: 768,
  readingMaxWidth: 720,
  contentMaxWidth: 1200,
  citationRailWidth: 320,
} as const;

/** Breakpoints. Tailwind defaults, restated so hooks and CSS agree. */
export const BREAKPOINT = {
  sm: 640,
  md: 768,
  lg: 1024,
  xl: 1280,
  "2xl": 1536,
} as const;

export type Breakpoint = keyof typeof BREAKPOINT;

/* ------------------------------------------------------------------- Z-INDEX */

export const Z_INDEX = {
  base: 0,
  sticky: 10,
  sidebar: 20,
  topbar: 30,
  dropdown: 40,
  overlay: 50,
  modal: 60,
  toast: 70,
  tooltip: 80,
} as const;
