/**
 * Hook barrel. Import from "@/hooks" so a hook can be renamed or relocated
 * without touching every consumer.
 */

export { useLocalStorage } from "./use-local-storage";
export {
  useMediaQuery,
  useBreakpoint,
  useIsDesktop,
  usePrefersReducedMotion,
} from "./use-media-query";
export {
  useTheme,
  useMotionPreference,
  type ThemePreference,
  type ResolvedTheme,
} from "./use-theme";
export { useHotkey } from "./use-hotkeys";
export {
  useSidebar,
  useSidebarState,
  SidebarProvider,
  type SidebarState,
} from "./use-sidebar";
export { useDocumentTitle } from "./use-document-title";
export { useCopyToClipboard } from "./use-copy-to-clipboard";
export {
  useConversations,
  useConversation,
  useConversationsStatus,
} from "./use-conversations";
export { AuthProvider, useAuth, type AuthStatus } from "./use-auth";
export { useProposals, useSavedProposal } from "./use-proposals";
