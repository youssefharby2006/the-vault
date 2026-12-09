/**
 * The Vault | Sidebar structure
 * -----------------------------------------------------------------------------
 * Deliberately separate from nav.config.ts.
 *
 * nav.config.ts is the route registry: it generates the router, so every entry
 * there must be a real route. The rail shows something different now, which is
 * two actions, a chat history and one destination. Those are not a mirror of
 * the route table, and forcing them into it would mean inventing routes to
 * satisfy a sidebar rather than the reverse.
 *
 * So: routes stay declared in nav.config.ts, the rail's presentation is
 * declared here, and the two meet only at a path string.
 */

import {
  FilePlus2,
  History,
  Info,
  MessageSquarePlus,
  type LucideIcon,
} from "lucide-react";

export interface SidebarAction {
  readonly id: string;
  readonly label: string;
  readonly path: string;
  readonly icon: LucideIcon;
  /** Shown in the tooltip when the rail is collapsed. */
  readonly hint: string;
  /** True for the rows that start something new, so they go dark the moment a
   *  session is open rather than staying lit alongside it. */
  readonly exact?: boolean;
}

/** The primary actions, directly under the mark. */
export const SIDEBAR_ACTIONS: readonly SidebarAction[] = [
  {
    id: "new-chat",
    label: "New chat",
    path: "/ask",
    icon: MessageSquarePlus,
    hint: "Start a new question",
    exact: true,
  },
  {
    id: "new-proposal",
    label: "New proposal",
    path: "/build-proposal",
    icon: FilePlus2,
    hint: "Build a proposal from a brief, or from scratch",
    exact: true,
  },
] as const;

/** Bottom of the rail. */
export const SIDEBAR_ABOUT: SidebarAction = {
  id: "about",
  label: "About The Vault",
  path: "/about",
  icon: Info,
  hint: "What The Vault does and where answers come from",
};

/** Collapsed stand-in for the history section. Expands the rail on click. */
export const SIDEBAR_HISTORY_ICON: LucideIcon = History;
