/**
 * The Vault | Topbar
 * -----------------------------------------------------------------------------
 * Deliberately thin. On a 52px bar there is room for the current location, one
 * search affordance and one status, and nothing else earns the space.
 *
 * The search field is a button, not an input: it opens search over past chats
 * and proposals (SearchPalette). Two places to type a question would be one
 * too many in a product whose whole interface is a question box.
 */

import * as React from "react";

import { Menu, Search } from "lucide-react";
import { useLocation } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/common/Kbd";
import { ThemeToggle } from "@/components/common/ThemeToggle";
import { useSidebar } from "@/hooks";
import { cn, modifierKey } from "@/lib/utils";
import { findActiveNavItem } from "@/navigation/nav.config";

import { AccountMenu } from "./AccountMenu";

interface TopbarProps {
  onOpenSearch?: () => void;
  /** Rendered on the right. Page-specific actions belong here, not in the page. */
  actions?: React.ReactNode;
}

export function Topbar({ onOpenSearch, actions }: TopbarProps) {
  const { isDesktop, setMobileOpen } = useSidebar();
  const { pathname } = useLocation();
  const active = findActiveNavItem(pathname);

  return (
    <header
      className={cn(
        "sticky top-0 z-30 flex h-topbar shrink-0 items-center gap-2",
        "hairline-b bg-canvas/80 px-3 backdrop-blur-xl",
      )}
    >
      {!isDesktop ? (
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={() => {
            setMobileOpen(true);
          }}
          aria-label="Open navigation"
          className="text-secondary"
        >
          <Menu />
        </Button>
      ) : null}

      {/* Current location. A single label, not a breadcrumb chain: the
          information architecture is two levels deep, so a chain would be
          decoration pretending to be orientation. */}
      <div className="flex min-w-0 items-baseline gap-2.5">
        <h1 className="truncate text-sm font-semibold text-primary">
          {active?.label ?? "The Vault"}
        </h1>
        {active?.description ? (
          <p className="hidden truncate text-caption text-tertiary lg:block">
            {active.description}
          </p>
        ) : null}
      </div>

      <div className="ml-auto flex items-center gap-1.5">
        <Button
          variant="outline"
          size="sm"
          onClick={onOpenSearch}
          className="hidden gap-2 pr-1.5 text-tertiary sm:flex"
        >
          <Search />
          <span className="hidden md:inline">Search chats</span>
          <Kbd className="ml-2">{modifierKey()}K</Kbd>
        </Button>

        <Button
          variant="ghost"
          size="icon-sm"
          onClick={onOpenSearch}
          aria-label="Search chats"
          className="text-tertiary sm:hidden"
        >
          <Search />
        </Button>

        <ThemeToggle />

        {/* Last, so the way out of the product is in the corner every product
            puts it in. */}
        <AccountMenu />

        {actions}
      </div>
    </header>
  );
}
