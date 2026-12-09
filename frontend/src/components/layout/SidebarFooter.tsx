/**
 * The Vault | Sidebar footer
 * -----------------------------------------------------------------------------
 * Two jobs, both about trust rather than chrome:
 *   1. name the signed-in person and their role, because the role claim
 *      governs what retrieval will eventually filter
 *   2. state plainly that the system is running on premise, which is the one
 *      fact that makes a consultant willing to paste client detail into it
 */

import * as React from "react";
import { Check, ChevronsUpDown, LogOut, Monitor, Moon, Sun } from "lucide-react";

import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useAuth, useTheme, type ThemePreference } from "@/hooks";
import { cn } from "@/lib/utils";
import type { Role, SessionUser } from "@/types/domain";

/** Shown only where the shell renders without a session behind it, which is
 *  the design-system page. Everywhere else the signed-in person is real. */
const PLACEHOLDER_USER: SessionUser = {
  id: "u_placeholder",
  name: "Signed-out preview",
  email: "not-signed-in@local",
  role: "employee",
};

const THEME_OPTIONS: {
  value: ThemePreference;
  label: string;
  icon: typeof Sun;
}[] = [
  { value: "dark", label: "Dark", icon: Moon },
  { value: "light", label: "Light", icon: Sun },
  { value: "system", label: "Match system", icon: Monitor },
];

export function SidebarFooter({
  collapsed,
  role,
  user: override,
}: {
  collapsed: boolean;
  role?: Role;
  user?: SessionUser;
}) {
  const { preference, setPreference } = useTheme();
  const { user: sessionUser, logOut } = useAuth();
  const [signingOut, setSigningOut] = React.useState(false);

  const user = override ?? sessionUser ?? PLACEHOLDER_USER;
  const shownRole = role ?? user.role;
  const initials = user.name
    .split(" ")
    .map((part) => part[0])
    .slice(0, 2)
    .join("");

  // The route guard sends them to sign-in the moment the session drops, so
  // there is no navigation to do here.
  async function handleSignOut() {
    setSigningOut(true);
    try {
      await logOut();
    } finally {
      setSigningOut(false);
    }
  }

  return (
    <div className="hairline-t flex flex-col gap-2 p-2">
      {/* Residency statement. Small, permanent, and load-bearing. */}
      {collapsed ? null : (
        <div
          className={cn(
            "flex items-center gap-2 rounded-md px-2.5 py-2",
            "border border-ok-border/60 bg-ok-bg/60",
          )}
        >
          <Check className="size-3.5 shrink-0 text-ok" />
          <span className="text-caption leading-snug text-secondary">
            Running on company hardware
          </span>
        </div>
      )}

      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            className={cn(
              "h-auto w-full justify-start gap-2.5 px-2 py-2",
              collapsed && "justify-center px-0",
            )}
            aria-label="Account and appearance"
          >
            <Avatar>
              {user.avatarUrl ? (
                <AvatarImage src={user.avatarUrl} alt="" />
              ) : null}
              <AvatarFallback>{initials}</AvatarFallback>
            </Avatar>
            {collapsed ? null : (
              <>
                <span className="flex min-w-0 flex-col items-start">
                  <span className="w-full truncate text-sm font-medium text-primary">
                    {user.name}
                  </span>
                  <span className="eyebrow text-[9px]">{shownRole}</span>
                </span>
                <ChevronsUpDown className="ml-auto size-3.5 text-disabled" />
              </>
            )}
          </Button>
        </DropdownMenuTrigger>

        <DropdownMenuContent side="top" align="start" className="w-60">
          <DropdownMenuLabel>Appearance</DropdownMenuLabel>
          <DropdownMenuRadioGroup
            value={preference}
            onValueChange={(value) => {
              setPreference(value as ThemePreference);
            }}
          >
            {THEME_OPTIONS.map(({ value, label, icon: Icon }) => (
              <DropdownMenuRadioItem key={value} value={value}>
                <Icon />
                {label}
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>

          <DropdownMenuSeparator />

          {/* Not DropdownMenuLabel: that primitive is the eyebrow treatment,
              which upper-cases an email address into something unreadable. */}
          <div className="truncate px-2 py-1.5 text-caption text-tertiary">
            {user.email}
          </div>

          <DropdownMenuItem
            disabled={signingOut || !sessionUser}
            onSelect={(event) => {
              // The menu would otherwise close before the request is sent, and
              // the disabled state would never be seen.
              event.preventDefault();
              void handleSignOut();
            }}
          >
            <LogOut />
            {signingOut ? "Signing out" : "Sign out"}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}
