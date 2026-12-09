/**
 * The Vault | Application shell
 * -----------------------------------------------------------------------------
 * The single layout every authenticated route renders inside. It owns the
 * sidebar state, the topbar, and one scroll container, and nothing else. Pages
 * receive a clean area and never manage their own chrome.
 *
 * Scroll model: the shell scrolls the content column only. The rail and the
 * topbar stay fixed, which matters because an answer with twenty citations is
 * long and losing the navigation while reading it would be a regression.
 */

import * as React from "react";
import { Outlet } from "react-router-dom";

import { MobileNav } from "./MobileNav";
import { SearchPalette } from "./SearchPalette";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";
import { SidebarProvider, useAuth, useHotkey, useSidebarState } from "@/hooks";
import { cn } from "@/lib/utils";
import type { Role } from "@/types/domain";

interface AppShellProps {
  /** Overrides the signed-in person's role. For the design-system page, which
   *  renders the shell without a session behind it. */
  role?: Role;
}

export function AppShell({ role: override }: AppShellProps) {
  // The role claim, straight from the session. Nothing is gated on it in the
  // MVP; it flows through so that turning FLAGS.rbac on is a filter change
  // rather than a plumbing exercise.
  const { role: sessionRole } = useAuth();
  const role = override ?? sessionRole;
  const sidebar = useSidebarState();
  const [searchOpen, setSearchOpen] = React.useState(false);

  // Global shortcuts. Search opens from anywhere, the composer included,
  // because that is where a person's hands already are.
  useHotkey(
    "mod+k",
    () => {
      setSearchOpen(true);
    },
    { enableInFormFields: true },
  );
  useHotkey("mod+b", sidebar.toggleCollapsed);

  return (
    <SidebarProvider value={sidebar}>
      <a href="#main" className="skip-link text-sm font-medium">
        Skip to content
      </a>

      <div className="flex h-dvh overflow-hidden bg-canvas">
        {/* Desktop rail. Width is animated, not toggled, so collapsing reads
            as one motion rather than a jump. */}
        {sidebar.isDesktop ? (
          <aside
            className={cn(
              "relative z-20 shrink-0 border-r border-border-subtle",
              "transition-[width] duration-[240ms] ease-standard",
              sidebar.collapsed ? "w-sidebar-collapsed" : "w-sidebar",
            )}
          >
            <Sidebar role={role} />
          </aside>
        ) : (
          <MobileNav role={role} />
        )}

        <div className="flex min-w-0 flex-1 flex-col">
          <Topbar
            onOpenSearch={() => {
              setSearchOpen(true);
            }}
          />

          <main
            id="main"
            tabIndex={-1}
            className="flex-1 overflow-x-hidden overflow-y-auto focus-visible:outline-none"
          >
            <Outlet />
          </main>
        </div>
      </div>

      {/* Mounted only while open, so each opening starts from an empty query
          rather than the last search. */}
      {searchOpen ? (
        <SearchPalette
          onClose={() => {
            setSearchOpen(false);
          }}
        />
      ) : null}
    </SidebarProvider>
  );
}
