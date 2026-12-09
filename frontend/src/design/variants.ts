/**
 * The Vault | Shared variant recipes
 * -----------------------------------------------------------------------------
 * These are the styling contracts. A component composes a recipe from here;
 * it does not invent padding, radius or colour of its own. If a new visual
 * treatment is needed, it is added here so every consumer inherits it.
 */

import { cva, type VariantProps } from "class-variance-authority";

/* -------------------------------------------------------------------- FOCUS */

/** The one focus treatment. Applied by every interactive recipe. */
export const focusRing =
  "outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-canvas";

/** Disabled treatment, applied consistently rather than per component. */
export const disabledState =
  "disabled:pointer-events-none disabled:opacity-45 aria-disabled:pointer-events-none aria-disabled:opacity-45";

/* ------------------------------------------------------------------ BUTTONS */

export const buttonVariants = cva(
  [
    "inline-flex shrink-0 items-center justify-center gap-2 whitespace-nowrap",
    "font-medium select-none",
    "transition-[background-color,border-color,color,box-shadow,transform]",
    "duration-[120ms] ease-standard active:scale-[0.985]",
    "[&_svg]:pointer-events-none [&_svg]:shrink-0",
    focusRing,
    disabledState,
  ],
  {
    variants: {
      variant: {
        /** The single primary action on a surface. Never two at once. */
        primary:
          "bg-accent text-on-accent hover:bg-accent-hover active:bg-accent-active shadow-xs",
        /** Default action. Most buttons are this. */
        secondary:
          "bg-surface-raised text-primary border border-border hover:bg-surface-overlay hover:border-border-strong",
        /** Low-emphasis action inside dense UI. */
        ghost: "text-secondary hover:bg-surface-hover hover:text-primary",
        /** Reads as a link, behaves as a button. */
        link: "text-link underline-offset-4 hover:underline h-auto p-0",
        /** Destructive. Confirmation is the caller's responsibility. */
        danger:
          "bg-stop-bg text-stop border border-stop-border hover:bg-stop hover:text-on-accent",
        /** Quiet outline for toolbars. */
        outline:
          "border border-border text-secondary hover:bg-surface-hover hover:text-primary",
      },
      size: {
        xs: "h-6 rounded-sm px-2 text-caption [&_svg]:size-3",
        sm: "h-8 rounded-md px-2.5 text-sm [&_svg]:size-3.5",
        md: "h-9 rounded-md px-3.5 text-base [&_svg]:size-4",
        lg: "h-11 rounded-lg px-5 text-lg [&_svg]:size-[18px]",
        /** Square icon-only sizes. Callers must supply an aria-label. */
        "icon-sm": "size-8 rounded-md [&_svg]:size-4",
        icon: "size-9 rounded-md [&_svg]:size-4",
        "icon-lg": "size-11 rounded-lg [&_svg]:size-5",
      },
    },
    defaultVariants: { variant: "secondary", size: "md" },
  },
);

export type ButtonVariantProps = VariantProps<typeof buttonVariants>;

/* -------------------------------------------------------------------- CARDS */

export const surfaceVariants = cva("transition-colors duration-[120ms]", {
  variants: {
    elevation: {
      flat: "bg-surface",
      raised: "bg-surface-raised",
      overlay: "bg-surface-overlay shadow-overlay",
      inset: "bg-surface-inset",
    },
    bordered: {
      true: "border border-border",
      false: "",
    },
    radius: {
      none: "",
      sm: "rounded-sm",
      md: "rounded-md",
      lg: "rounded-lg",
      xl: "rounded-xl",
    },
    interactive: {
      true: `cursor-pointer hover:border-border-strong hover:bg-surface-overlay ${focusRing}`,
      false: "",
    },
  },
  defaultVariants: {
    elevation: "raised",
    bordered: true,
    radius: "lg",
    interactive: false,
  },
});

export type SurfaceVariantProps = VariantProps<typeof surfaceVariants>;

/* ------------------------------------------------------------------- BADGES */

export const badgeVariants = cva(
  [
    "inline-flex items-center gap-1.5 whitespace-nowrap border",
    "font-medium transition-colors duration-[120ms]",
    "[&_svg]:size-3 [&_svg]:shrink-0",
  ],
  {
    variants: {
      tone: {
        neutral: "bg-surface-overlay text-secondary border-border",
        accent: "bg-accent-subtle text-accent-text border-accent-border",
        /* Provenance tones. These are the load-bearing ones. */
        internal: "bg-internal-bg text-internal border-internal-border",
        external: "bg-external-bg text-external border-external-border",
        withheld: "bg-withheld-bg text-withheld border-withheld-border",
        contested: "bg-contested-bg text-contested border-contested-border",
        /* Status tones. */
        ok: "bg-ok-bg text-ok border-ok-border",
        warn: "bg-warn-bg text-warn border-warn-border",
        stop: "bg-stop-bg text-stop border-stop-border",
        info: "bg-info-bg text-info border-info-border",
      },
      size: {
        sm: "h-5 rounded-sm px-1.5 text-eyebrow uppercase tracking-[0.08em] font-mono",
        md: "h-6 rounded-md px-2 text-caption",
      },
    },
    defaultVariants: { tone: "neutral", size: "md" },
  },
);

export type BadgeVariantProps = VariantProps<typeof badgeVariants>;

/* -------------------------------------------------------------------- INPUT */

export const inputVariants = cva(
  [
    "w-full bg-surface-inset text-primary placeholder:text-tertiary",
    "border border-border transition-[border-color,box-shadow,background-color]",
    "duration-[120ms] ease-standard",
    "hover:border-border-strong",
    "focus-visible:border-accent focus-visible:ring-2 focus-visible:ring-ring/25 focus-visible:outline-none",
    "aria-invalid:border-stop-border aria-invalid:ring-2 aria-invalid:ring-stop/20",
    disabledState,
  ],
  {
    variants: {
      size: {
        sm: "h-8 rounded-md px-2.5 text-sm",
        md: "h-9 rounded-md px-3 text-base",
        lg: "h-11 rounded-lg px-4 text-lg",
      },
    },
    defaultVariants: { size: "md" },
  },
);

export type InputVariantProps = VariantProps<typeof inputVariants>;

/* ------------------------------------------------------------- NAVIGATION */

export const navItemVariants = cva(
  [
    "group relative flex items-center gap-2.5 w-full",
    "rounded-md text-sm font-medium",
    "transition-[background-color,color] duration-[120ms] ease-standard",
    "[&_svg]:size-4 [&_svg]:shrink-0",
    focusRing,
  ],
  {
    variants: {
      state: {
        /** Not current. */
        default: "text-secondary hover:bg-surface-hover hover:text-primary",
        /** Current route. The violet bar is drawn by the component. */
        active: "bg-surface-selected text-primary",
        /** Behind a flag or not yet available. */
        disabled: "text-disabled pointer-events-none",
      },
      density: {
        comfortable: "h-9 px-2.5",
        compact: "h-8 px-2",
      },
    },
    defaultVariants: { state: "default", density: "comfortable" },
  },
);

export type NavItemVariantProps = VariantProps<typeof navItemVariants>;
