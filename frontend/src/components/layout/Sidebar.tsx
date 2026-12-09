import * as React from "react";

import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { MoreVertical, Trash2 } from "lucide-react";

import { VaultMark } from "@/assets/brand/VaultMark";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ScrollArea } from "@/components/ui/scroll-area";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { navItemVariants } from "@/design/variants";
import {
  useConversations,
  useConversationsStatus,
  useProposals,
  useSidebar,
} from "@/hooks";
import {
  chatPath,
  deleteConversation,
  DRAFT_PATH,
  type ConversationSummary,
} from "@/lib/conversations";
import { proposalPath } from "@/lib/proposals";
import { cn } from "@/lib/utils";
import {
  SIDEBAR_ABOUT,
  SIDEBAR_ACTIONS,
  SIDEBAR_HISTORY_ICON,
  type SidebarAction,
} from "@/navigation/sidebar.config";
import type { Role } from "@/types/domain";

import { SidebarToggle } from "./SidebarToggle";

/**
 * The Vault | Sidebar
 * -----------------------------------------------------------------------------
 * Three actions, the work worth coming back to, and one destination at the
 * foot. Nothing else.
 *
 * The whole rail is scoped with data-surface="sidebar", which re-points the
 * semantic surface tokens inside this subtree only: pale lavender on light,
 * recessed mauve on dark. Every class below therefore reads bg-surface,
 * text-accent-text, border-border as usual and picks up the rail's surface.
 * There is no colour literal in this file except the tooltip, which cannot
 * inherit the scope because it renders in a portal.
 *
 * Collapsed and expanded are the same list rendered two ways, not two lists.
 * A second collapsed-only structure is how a rail drifts out of step with
 * itself within a sprint.
 */

/** Tooltips render in a portal, outside the rail's scope, so they have to name
 *  the colour. The one place a colour appears literally. */
const TOOLTIP_CHROME = "border-mauve-800 bg-mauve-950 text-mauve-100";

interface SidebarProps {
  /** Accepted so the shell's call site is unchanged. Unused: the rail has no
   *  role-gated items, and RBAC is not built. */
  role?: Role;
  /** `sheet` is the mobile slide-over, where collapsing does not apply. */
  variant?: "rail" | "sheet";
  onNavigate?: () => void;
}

export function Sidebar({ variant = "rail", onNavigate }: SidebarProps) {
  const { collapsed, toggleCollapsed } = useSidebar();
  const isCollapsed = variant === "rail" && collapsed;

  return (
    <div
      data-surface="sidebar"
      className="flex h-full flex-col bg-surface text-secondary"
    >
      <SidebarHeader
        isCollapsed={isCollapsed}
        showToggle={variant === "rail"}
        onToggle={toggleCollapsed}
      />

      <nav
        aria-label="Main"
        className={cn(
          "flex min-h-0 flex-1 flex-col",
          isCollapsed ? "px-2" : "px-2.5",
        )}
      >
        {/* Actions. Present in both states. */}
        <div className="flex flex-col gap-0.5 pt-3">
          {SIDEBAR_ACTIONS.map((action) => (
            <SidebarLink
              key={action.id}
              item={action}
              collapsed={isCollapsed}
              onNavigate={onNavigate}
              exact={action.exact === true}
            />
          ))}
        </div>

        {isCollapsed ? (
          <CollapsedHistoryButton onExpand={toggleCollapsed} />
        ) : (
          <SavedSessions onNavigate={onNavigate} />
        )}
      </nav>

      {/* About, pinned to the foot. */}
      <div
        className={cn("hairline-t shrink-0 py-2", isCollapsed ? "px-2" : "px-2.5")}
      >
        <SidebarLink
          item={SIDEBAR_ABOUT}
          collapsed={isCollapsed}
          onNavigate={onNavigate}
        />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------- HEADER */

function SidebarHeader({
  isCollapsed,
  showToggle,
  onToggle,
}: {
  isCollapsed: boolean;
  showToggle: boolean;
  onToggle: () => void;
}) {
  const toggle = <SidebarToggle collapsed={isCollapsed} onToggle={onToggle} />;

  return (
    <div
      className={cn(
        "hairline-b flex h-topbar shrink-0 items-center gap-2",
        isCollapsed ? "justify-center px-2" : "px-2.5",
      )}
    >
      {!showToggle ? (
        <StaticMark />
      ) : isCollapsed ? (
        // The tooltip states the outcome in words, the mark states it in
        // motion. Both, because either one alone leaves it a guess.
        <Tooltip>
          <TooltipTrigger asChild>{toggle}</TooltipTrigger>
          <TooltipContent side="right" className={TOOLTIP_CHROME}>
            Open navigation
          </TooltipContent>
        </Tooltip>
      ) : (
        toggle
      )}

      {/* Wordmark. Collapses to zero width rather than unmounting, so it
          slides out with the rail instead of popping. */}
      <span
        aria-hidden={isCollapsed}
        className={cn(
          "flex flex-col leading-none whitespace-nowrap",
          "transition-[opacity,transform] duration-[200ms] ease-standard",
          isCollapsed
            ? "pointer-events-none w-0 -translate-x-1 overflow-hidden opacity-0"
            : "translate-x-0 opacity-100",
        )}
      >
        <span className="eyebrow text-[9px] leading-none">The</span>
        <span className="text-primary mt-0.5 text-[15px] leading-none font-semibold tracking-tight">
          Vault
        </span>
      </span>
    </div>
  );
}

/** Non-interactive mark for the mobile sheet, where the sheet's own close
 *  control already handles dismissal and a collapse toggle is meaningless. */
function StaticMark() {
  return <VaultMark size={24} aria-hidden className="text-accent-text" />;
}

/* -------------------------------------------------------------------- ITEMS */

/**
 * Active-state resolution, done here rather than left to NavLink.
 *
 * The router matches on pathname only, so "/ask" and "/ask?c=c1" are the same
 * route to it. NavLink would therefore light New chat and all eight history rows
 * simultaneously and stamp aria-current="page" on every one of them, which is
 * both visually wrong and a lie to a screen reader. Link plus an explicit
 * comparison is the correct trade.
 */
function useActiveMatcher() {
  const { pathname, search } = useLocation();

  return React.useCallback(
    (path: string, exact: boolean) => {
      const [base = "", query = ""] = path.split("?");
      const currentQuery = search.replace(/^\?/, "");
      if (exact) return pathname === base && currentQuery === query;
      return pathname === base || pathname.startsWith(`${base}/`);
    },
    [pathname, search],
  );
}

function SidebarLink({
  item,
  collapsed,
  onNavigate,
  exact = false,
}: {
  item: SidebarAction;
  collapsed: boolean;
  onNavigate?: () => void;
  /** A row that starts something new must not stay lit while a session
   *  opened from it is showing. */
  exact?: boolean;
}) {
  const Icon = item.icon;
  const isActive = useActiveMatcher();
  const active = isActive(item.path, exact);

  const link = (
    <Link
      to={item.path}
      onClick={onNavigate}
      aria-current={active ? "page" : undefined}
      className={cn(
        navItemVariants({ state: active ? "active" : "default" }),
        collapsed && "justify-center px-0",
      )}
    >
      <ActiveBar active={active} />
      <Icon className={active ? "text-accent-text" : "text-tertiary"} />
      <ItemLabel collapsed={collapsed}>{item.label}</ItemLabel>
    </Link>
  );

  if (!collapsed) return link;

  return (
    <Tooltip>
      <TooltipTrigger asChild>{link}</TooltipTrigger>
      <TooltipContent side="right" className={TOOLTIP_CHROME}>
        <span className="block font-medium">{item.label}</span>
        <span className="block opacity-70">{item.hint}</span>
      </TooltipContent>
    </Tooltip>
  );
}

/** Active marker: a short bar on the rail edge. Survives collapse unchanged,
 *  which a filled pill does not. */
function ActiveBar({ active }: { active: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "absolute top-1/2 left-0 w-[2px] -translate-y-1/2 rounded-full bg-accent-hover",
        "transition-[height,opacity] duration-[180ms] ease-standard",
        active ? "h-4 opacity-100" : "h-0 opacity-0",
      )}
    />
  );
}

function ItemLabel({
  collapsed,
  children,
}: {
  collapsed: boolean;
  children: React.ReactNode;
}) {
  if (collapsed) return <span className="sr-only">{children}</span>;
  return (
    <span className="animate-fade-in truncate whitespace-nowrap">{children}</span>
  );
}

/* ------------------------------------------------------------------ HISTORY */

/**
 * Collapsed stand-in for the history list. Eight chat rows cannot be icons
 * without becoming eight identical squares, so the section collapses to one
 * control that reopens the rail.
 */
function CollapsedHistoryButton({ onExpand }: { onExpand: () => void }) {
  const Icon = SIDEBAR_HISTORY_ICON;

  return (
    <div className="flex flex-col gap-0.5 pt-3">
      <div aria-hidden className="mx-auto mb-2.5 h-px w-5 bg-border-subtle" />
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            onClick={onExpand}
            className={cn(
              navItemVariants({ state: "default" }),
              "justify-center px-0",
            )}
          >
            <Icon className="text-tertiary" />
            <span className="sr-only">Previous chats</span>
          </button>
        </TooltipTrigger>
        <TooltipContent side="right" className={TOOLTIP_CHROME}>
          <span className="block font-medium">Previous chats</span>
          <span className="block opacity-70">Opens the navigation</span>
        </TooltipContent>
      </Tooltip>
    </div>
  );
}

/**
 * Saved work, in two groups: proposals being built, then questions asked.
 *
 * Both come from their own store rather than from a constant, so ordering,
 * titles and membership are the stores' business and this renders what it is
 * given. They share one scroll region because they are one list of things to
 * come back to, and two independently scrolling panes in a 240px rail is a
 * worse experience than one that scrolls.
 *
 * Proposals go first, and appear only when there are any. They are the longer
 * pieces of work, more often returned to, and an empty heading in a rail is
 * noise.
 */
function SavedSessions({ onNavigate }: { onNavigate?: () => void }) {
  const conversations = useConversations();
  const proposals = useProposals();
  const status = useConversationsStatus();
  const isActive = useActiveMatcher();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();

  async function remove(id: string) {
    const removed = await deleteConversation(id);
    // Leaving the URL pointing at a conversation that no longer exists would
    // render as a draft with a highlighted row that has gone. Only move when
    // the delete actually happened.
    if (removed && searchParams.get("c") === id) {
      void navigate(DRAFT_PATH, { replace: true });
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col pt-5">
      <ScrollArea className="min-h-0 flex-1">
        {proposals.length > 0 ? (
          <SessionGroup label="Proposals">
            {proposals.map((proposal) => (
              <SessionRow
                key={proposal.id}
                path={proposalPath(proposal.id)}
                title={proposal.title}
                onNavigate={onNavigate}
              />
            ))}
          </SessionGroup>
        ) : null}

        <span
          className={cn(
            "eyebrow block shrink-0 px-2.5 pb-1.5",
            proposals.length > 0 && "pt-4",
          )}
        >
          Previous chats
        </span>

        {/* Three states, not two. "Loading" and "you have no conversations"
            look identical as an empty list and mean opposite things, and the
            second one is a claim worth being sure about. */}
        {status === "loading" ? (
          <p className="px-2.5 py-1 text-caption text-tertiary">Loading</p>
        ) : status === "error" ? (
          <p className="px-2.5 py-1 text-caption text-warn">
            Could not load your chats
          </p>
        ) : conversations.length === 0 ? (
          <p className="px-2.5 py-1 text-caption text-tertiary">
            Your questions will appear here
          </p>
        ) : (
          <ul className="flex w-full min-w-0 flex-col gap-0.5 pb-2">
            {conversations.map((chat) => (
              <ChatRow
                key={chat.id}
                chat={chat}
                active={isActive(chatPath(chat.id), true)}
                onNavigate={onNavigate}
                onDelete={() => {
                  void remove(chat.id);
                }}
              />
            ))}
          </ul>
        )}
      </ScrollArea>
    </div>
  );
}

function SessionGroup({
  label,
  spaced = false,
  children,
}: {
  label: string;
  /** Set on every group after the first, so the headings do not run together. */
  spaced?: boolean;
  children: React.ReactNode;
}) {
  return (
    <div className={cn("flex flex-col", spaced && "pt-4")}>
      <span className="eyebrow shrink-0 px-2.5 pb-1.5">{label}</span>
      <ul className="flex flex-col gap-0.5 pb-2">{children}</ul>
    </div>
  );
}

function SessionRow({
  path,
  title,
  onNavigate,
}: {
  path: string;
  title: string;
  onNavigate?: () => void;
}) {
  const isActive = useActiveMatcher();
  const active = isActive(path, true);

  return (
    <li>
      <Link
        to={path}
        onClick={onNavigate}
        title={title}
        aria-current={active ? "page" : undefined}
        className={navItemVariants({
          state: active ? "active" : "default",
          density: "compact",
        })}
      >
        <ActiveBar active={active} />
        <span className="truncate">{title}</span>
      </Link>
    </li>
  );
}

/**
 * One conversation in the rail, and the one thing you can do to it.
 *
 * The menu button appears on hover and on keyboard focus, and stays visible
 * while its menu is open. Hover alone would put delete out of reach of anyone
 * not using a mouse. Delete sits behind a menu rather than on the row because
 * it is not recoverable and a stray click should not reach it.
 */
function ChatRow({
  chat,
  active,
  onNavigate,
  onDelete,
}: {
  chat: ConversationSummary;
  active: boolean;
  onNavigate?: () => void;
  onDelete: () => void;
}) {
  const [menuOpen, setMenuOpen] = React.useState(false);

  return (
    <li className="group/row relative">
      <Link
        to={chatPath(chat.id)}
        onClick={onNavigate}
        title={chat.title}
        aria-current={active ? "page" : undefined}
        className={cn(
          navItemVariants({
            state: active ? "active" : "default",
            density: "compact",
          }),
          // Room for the menu button, so a long title does not run under it.
          "pr-7",
        )}
      >
        <ActiveBar active={active} />
        {/* min-w-0 is what makes `truncate` work: a flex item will not shrink
            below its content width without it, so the title overflowed the row
            instead of ellipsising, and ran across the menu button. */}
        <span className="min-w-0 flex-1 truncate">{chat.title}</span>
      </Link>

      <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            aria-label={`Options for ${chat.title}`}
            className={cn(
              "absolute top-1/2 right-1 grid size-6 -translate-y-1/2 place-items-center",
              "rounded-md text-tertiary transition-opacity hover:bg-surface-hover hover:text-primary",
              "focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
              // Always shown. It used to appear only on hover, which made it
              // undiscoverable: people could not find how to delete a chat at
              // all. Delete still sits behind the menu, so a stray click does
              // not reach it, but finding the menu is no longer a puzzle.
              "opacity-100",
            )}
          >
            <MoreVertical className="size-3.5" />
          </button>
        </DropdownMenuTrigger>

        <DropdownMenuContent side="right" align="start" className="w-44">
          <DropdownMenuItem onSelect={onDelete}>
            <Trash2 />
            Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </li>
  );
}
