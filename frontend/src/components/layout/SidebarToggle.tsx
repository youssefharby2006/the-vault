import { VaultMark } from "@/assets/brand/VaultMark";
import { cn } from "@/lib/utils";

/**
 * The Vault | Sidebar toggle
 * -----------------------------------------------------------------------------
 * The rail's control is the mark itself.
 *
 * At rest it is the brand mark. On hover or keyboard focus the mark steps back
 * and a chevron resolves in its place, pointing the way the rail will move.
 * The chevron is what makes the affordance unambiguous: without it an animated
 * logo is decorative; with it, the control states its outcome.
 */

interface SidebarToggleProps {
  collapsed: boolean;
  onToggle: () => void;
}

export function SidebarToggle({ collapsed, onToggle }: SidebarToggleProps) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={!collapsed}
      aria-label={collapsed ? "Open navigation" : "Collapse navigation"}
      className={cn(
        "group relative grid size-9 shrink-0 place-items-center rounded-lg",
        "text-accent-text transition-colors duration-[180ms] ease-standard",
        "hover:bg-surface-hover hover:text-primary",
        "focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2",
        "focus-visible:ring-offset-canvas focus-visible:outline-none",
      )}
    >
      <VaultMark
        size={24}
        aria-hidden
        className={cn(
          "transition-[transform,opacity] duration-[180ms] ease-out",
          "group-hover:scale-75 group-hover:opacity-0",
          "group-focus-visible:scale-75 group-focus-visible:opacity-0",
        )}
      />

      {/* Direction: it points the way the rail is about to move. */}
      <svg
        width="24"
        height="24"
        viewBox="0 0 32 32"
        fill="none"
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute inset-0 m-auto scale-75 opacity-0",
          "transition-[transform,opacity] duration-[220ms] ease-out",
          "group-hover:scale-100 group-hover:opacity-100",
          "group-focus-visible:scale-100 group-focus-visible:opacity-100",
        )}
      >
        <path
          d={collapsed ? "M13 10l6 6-6 6" : "M19 10l-6 6 6 6"}
          stroke="currentColor"
          strokeWidth="2.5"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    </button>
  );
}
