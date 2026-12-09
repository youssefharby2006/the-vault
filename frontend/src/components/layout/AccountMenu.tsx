/**
 * The Vault | Account menu
 * -----------------------------------------------------------------------------
 * Who is signed in, and the way out. Lives in the topbar because that is the
 * one piece of chrome present on every route and at every width.
 *
 * Not SidebarFooter. That component holds the same identity plus a theme
 * picker, and the rail it was written for no longer renders it; putting it back
 * now would give the product two account menus and three theme controls. This
 * one does the single job the topbar has room for.
 *
 * The role is shown next to the name deliberately. RBAC is not enforced in the
 * MVP, and a person who can see they are signed in as an administrator is a
 * person who will notice when that is wrong.
 */

import * as React from "react";
import { LogOut, UserRound } from "lucide-react";

import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useAuth } from "@/hooks";

export function AccountMenu() {
  const { user, logOut } = useAuth();
  const [signingOut, setSigningOut] = React.useState(false);

  // The shell renders without a session on the design-system route. Nothing to
  // show there, and an avatar with no one behind it is worse than no avatar.
  if (!user) return null;

  const initials =
    user.name
      .split(" ")
      .map((part) => part[0] ?? "")
      .slice(0, 2)
      .join("")
      .toUpperCase() || "?";

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          className="text-tertiary"
          aria-label={`Account: ${user.name}`}
        >
          <Avatar className="size-6">
            {user.avatarUrl ? <AvatarImage src={user.avatarUrl} alt="" /> : null}
            <AvatarFallback className="text-[10px]">{initials}</AvatarFallback>
          </Avatar>
        </Button>
      </DropdownMenuTrigger>

      <DropdownMenuContent align="end" className="w-64">
        {/* A plain block, not DropdownMenuLabel: that primitive bakes in the
            eyebrow treatment, which is right for a section heading such as
            "Appearance" and wrong for a person's name and address. */}
        <div className="flex items-start gap-2.5 px-2 py-1.5">
          <UserRound className="mt-0.5 size-4 shrink-0 text-tertiary" />
          <span className="flex min-w-0 flex-col">
            <span className="truncate text-sm font-medium text-primary">
              {user.name}
            </span>
            <span className="truncate text-caption text-tertiary">{user.email}</span>
            <span className="eyebrow mt-1 text-[9px]">{user.role}</span>
          </span>
        </div>

        <DropdownMenuSeparator />

        <DropdownMenuItem
          disabled={signingOut}
          onSelect={(event) => {
            // Without this the menu closes before the request is sent and the
            // pending state is never seen. The route guard handles the
            // navigation once the session drops.
            event.preventDefault();
            setSigningOut(true);
            void logOut().finally(() => {
              setSigningOut(false);
            });
          }}
        >
          <LogOut />
          {signingOut ? "Signing out" : "Sign out"}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
