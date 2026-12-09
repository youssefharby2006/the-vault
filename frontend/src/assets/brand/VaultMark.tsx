/**
 * The Vault | Brand mark
 * -----------------------------------------------------------------------------
 * A safe with three leaves above it: the vault that keeps the company's
 * knowledge, under the Meticulosity leaves. Drawn as vector rather than shipped
 * as a raster, so it stays crisp at 16px in a tab and at 96px in an empty
 * state, and takes its colour from `currentColor` instead of a palette of PNGs.
 *
 * `VaultGlyph` is the shapes alone, so the favicon, the plate and the sidebar
 * toggle all draw the same mark rather than three copies that drift apart.
 */

import * as React from "react";

import { cn } from "@/lib/utils";

interface VaultMarkProps extends React.SVGProps<SVGSVGElement> {
  /** Pixel size for both axes. */
  size?: number;
  /** Animates the leaves on mount. Used once, on the login and empty states. */
  animated?: boolean;
}

export function VaultMark({
  size = 24,
  animated = false,
  className,
  ...props
}: VaultMarkProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      role="img"
      aria-label="The Vault"
      className={cn("shrink-0", className)}
      {...props}
    >
      <VaultGlyph animated={animated} />
    </svg>
  );
}

/** The mark's shapes on a 32 by 32 grid, without the svg around them. */
export function VaultGlyph({ animated = false }: { animated?: boolean }) {
  return (
    <>
      {/* Leaves. The one part that moves, and only where `animated` asks. */}
      <g
        fill="currentColor"
        className={animated ? "origin-center animate-pulse-soft" : undefined}
      >
        <ellipse cx="16" cy="4.6" rx="1.7" ry="3.4" />
        <ellipse
          cx="9.6"
          cy="6.4"
          rx="1.5"
          ry="3"
          transform="rotate(-38 9.6 6.4)"
        />
        <ellipse
          cx="22.4"
          cy="6.4"
          rx="1.5"
          ry="3"
          transform="rotate(38 22.4 6.4)"
        />
      </g>

      {/* Body, then the door set into it. */}
      <rect
        x="4.5"
        y="11"
        width="23"
        height="16.5"
        rx="3.2"
        stroke="currentColor"
        strokeWidth="2.2"
      />
      <rect
        x="8"
        y="14"
        width="13.5"
        height="10.5"
        rx="1.8"
        stroke="currentColor"
        strokeWidth="1.6"
      />

      {/* Handle: three spokes on a hub, centred on the door. */}
      <g stroke="currentColor" strokeWidth="1.6" strokeLinecap="round">
        <path d="M14.75 19.25v-3.1" />
        <path d="M14.75 19.25l-2.7 1.55" />
        <path d="M14.75 19.25l2.7 1.55" />
      </g>
      <circle cx="14.75" cy="19.25" r="1.2" fill="currentColor" />

      {/* Hinges on the right, feet underneath. */}
      <g fill="currentColor">
        <rect x="23" y="15" width="2.2" height="2.6" rx="0.6" />
        <rect x="23" y="20.9" width="2.2" height="2.6" rx="0.6" />
        <rect x="7.5" y="27" width="3" height="2.4" rx="0.7" />
        <rect x="21.5" y="27" width="3" height="2.4" rx="0.7" />
      </g>
    </>
  );
}

/**
 * Mark in a tinted plate. Used in the sidebar header and the topbar, where the
 * glyph needs to hold its own against surrounding type.
 */
export function VaultMarkPlate({
  size = 28,
  className,
}: {
  size?: number;
  className?: string;
}) {
  return (
    <span
      className={cn(
        "grid place-items-center rounded-lg",
        "bg-accent text-on-accent shadow-xs",
        className,
      )}
      style={{ width: size, height: size }}
    >
      {/* Larger in its plate than the old aperture was: the safe has more
          detail, and at 62% its handle disappeared at sidebar size. */}
      <VaultMark size={Math.round(size * 0.74)} />
    </span>
  );
}
