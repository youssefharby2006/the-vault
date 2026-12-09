import * as React from "react";

import { STORAGE_KEYS } from "@/lib/config";
import { useIsDesktop } from "./use-media-query";
import { useLocalStorage } from "./use-local-storage";

/**
 * Sidebar state, with two distinct behaviours by viewport:
 *   desktop  the rail is always mounted and collapses to icons only
 *   mobile   the rail is a slide-over sheet that opens and closes
 *
 * Keeping both in one hook means the shell does not branch on width itself.
 */
export interface SidebarState {
  readonly isDesktop: boolean;
  readonly collapsed: boolean;
  readonly toggleCollapsed: () => void;
  readonly mobileOpen: boolean;
  readonly setMobileOpen: (open: boolean) => void;
}

const SidebarContext = React.createContext<SidebarState | null>(null);

export function useSidebarState(): SidebarState {
  const isDesktop = useIsDesktop();
  const [collapsed, setCollapsed] = useLocalStorage<boolean>(
    STORAGE_KEYS.sidebarCollapsed,
    false,
  );
  const [mobileOpen, setMobileOpen] = React.useState(false);

  // Closing on breakpoint change avoids a sheet stranded open behind the rail.
  React.useEffect(() => {
    if (isDesktop) setMobileOpen(false);
  }, [isDesktop]);

  const toggleCollapsed = React.useCallback(() => {
    setCollapsed((prev) => !prev);
  }, [setCollapsed]);

  return React.useMemo(
    () => ({
      isDesktop,
      collapsed: isDesktop ? collapsed : false,
      toggleCollapsed,
      mobileOpen,
      setMobileOpen,
    }),
    [isDesktop, collapsed, toggleCollapsed, mobileOpen],
  );
}

export const SidebarProvider = SidebarContext.Provider;

export function useSidebar(): SidebarState {
  const context = React.useContext(SidebarContext);
  if (!context) {
    throw new Error("useSidebar must be used inside AppShell");
  }
  return context;
}
