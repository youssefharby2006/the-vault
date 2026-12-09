/**
 * Where a conversation lives in the URL.
 *
 * Conversation selection is a query parameter rather than React state because
 * the sidebar's existing active-state matcher already compares query strings,
 * so routing this way needed no change to how a row decides it is highlighted.
 * It also makes a conversation linkable and survives a reload for free.
 */
export function chatPath(id: string): string {
  return `/ask?c=${encodeURIComponent(id)}`;
}

/** The draft route: the chat page with nothing selected. */
export const DRAFT_PATH = "/ask";
