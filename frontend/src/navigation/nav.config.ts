/**
 * The Vault | Navigation structure
 * -----------------------------------------------------------------------------
 * One declaration, four consumers: the router, the sidebar, the breadcrumb and
 * the command palette. Adding a destination means editing this file and nothing
 * else. A route that exists in the router but not here is a bug, and the
 * reverse is a bug too.
 *
 * Grouping reflects the product's actual shape, not a generic dashboard:
 *   Ask       what a consultant does on a live call
 *   Knowledge what is in the corpus and how fresh it is
 *   Operate   whether the system is behaving and where the gaps are
 */

import {
  Activity,
  BookOpen,
  ClipboardList,
  Database,
  FileSearch,
  History,
  Info,
  MessagesSquare,
  PenLine,
  Settings,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";

import { FLAGS, type FeatureFlag } from "@/lib/config";
import type { Role } from "@/types/domain";

export interface NavItem {
  /** Stable key, also the command-palette id. */
  readonly id: string;
  readonly label: string;
  readonly path: string;
  readonly icon: LucideIcon;
  /** One line, used in tooltips and the command palette. Written for the
   *  consultant, in terms of what they control, not how it is built. */
  readonly description: string;
  /** Hidden entirely unless this flag is on. */
  readonly flag?: FeatureFlag;
  /** Minimum role. RBAC is not enforced in the MVP; this is the seam. */
  readonly role?: Role;
  /** Shown in the sidebar. Some routes are reachable but not listed. */
  readonly inSidebar?: boolean;
  readonly shortcut?: string;
}

export interface NavGroup {
  readonly id: string;
  readonly label: string;
  readonly items: readonly NavItem[];
}

export const NAV_GROUPS: readonly NavGroup[] = [
  {
    id: "ask",
    label: "Ask",
    items: [
      {
        id: "ask",
        label: "Ask a question",
        path: "/ask",
        icon: MessagesSquare,
        description: "Get a cited answer from internal knowledge",
        inSidebar: true,
        shortcut: "A",
      },
      {
        id: "build-proposal",
        label: "Build a proposal",
        path: "/build-proposal",
        icon: PenLine,
        description: "Answer a checklist and Vault assembles the proposal",
        inSidebar: true,
        shortcut: "B",
      },
      {
        id: "history",
        label: "History",
        path: "/history",
        icon: History,
        description: "Questions you have asked and the answers given",
        inSidebar: true,
      },
      {
        id: "reports",
        label: "Report to tasks",
        path: "/reports",
        icon: ClipboardList,
        description: "Upload a report and review the tasks it suggests",
        inSidebar: true,
        shortcut: "R",
      },
    ],
  },
  {
    id: "knowledge",
    label: "Knowledge",
    items: [
      {
        id: "sources",
        label: "Sources",
        path: "/sources",
        icon: Database,
        description: "What is connected and when it was last checked",
        inSidebar: true,
      },
      {
        id: "documents",
        label: "Documents",
        path: "/documents",
        icon: BookOpen,
        description: "Everything in the index, with freshness state",
        inSidebar: true,
      },
      {
        id: "document-detail",
        label: "Document",
        path: "/documents/:documentId",
        icon: BookOpen,
        description: "A single document and the chunks drawn from it",
        inSidebar: false,
      },
      {
        id: "gaps",
        label: "Content gaps",
        path: "/gaps",
        icon: FileSearch,
        description: "Questions the corpus could not answer",
        flag: "contentGaps",
        inSidebar: true,
      },
    ],
  },
  {
    id: "operate",
    label: "Operate",
    items: [
      {
        id: "activity",
        label: "Activity",
        path: "/activity",
        icon: Activity,
        description: "Routing decisions, confidence and per-stage timings",
        inSidebar: true,
      },
      {
        id: "trust",
        label: "Trust checks",
        path: "/trust",
        icon: ShieldCheck,
        description: "Citation validity, abstention rate and leak checks",
        inSidebar: true,
        role: "admin",
      },
      {
        id: "about",
        label: "About The Vault",
        path: "/about",
        icon: Info,
        description: "What The Vault does and where its answers come from",
        inSidebar: false,
      },
      {
        id: "settings",
        label: "Settings",
        path: "/settings",
        icon: Settings,
        description: "Appearance, keyboard shortcuts and your account",
        inSidebar: true,
        shortcut: ",",
      },
    ],
  },
] as const;

/** Every item, flattened. */
export const NAV_ITEMS: readonly NavItem[] = NAV_GROUPS.flatMap(
  (group) => group.items,
);

/** The landing route. Ask is the product, so Ask is home. */
export const HOME_PATH = "/ask";

/** Routes that render outside the app shell, because they exist for someone
 *  who is not signed in and has no sidebar, no history and no role yet. */
export const LOGIN_PATH = "/login";
export const SIGNUP_PATH = "/signup";

/** True when an item should be visible to this role with these flags. */
export function isNavItemVisible(item: NavItem, role: Role = "employee") {
  if (item.flag && !FLAGS[item.flag]) return false;
  // RBAC is not enforced in the MVP. When FLAGS.rbac turns on, this single
  // line becomes the enforcement point rather than a redesign.
  if (FLAGS.rbac && item.role === "admin" && role !== "admin") return false;
  return true;
}

/** Sidebar groups with hidden items and then empty groups removed. */
export function visibleNavGroups(role: Role = "employee"): NavGroup[] {
  return NAV_GROUPS.map((group) => ({
    ...group,
    items: group.items.filter(
      (item) => item.inSidebar && isNavItemVisible(item, role),
    ),
  })).filter((group) => group.items.length > 0);
}

/** Longest-prefix match, so /documents/:id keeps Documents highlighted. */
export function findActiveNavItem(pathname: string): NavItem | undefined {
  const candidates = NAV_ITEMS.filter((item) => {
    const base = item.path.split("/:")[0] ?? item.path;
    return pathname === base || pathname.startsWith(`${base}/`);
  });
  return candidates.sort((a, b) => b.path.length - a.path.length)[0];
}
