import * as React from "react";

import {
  getConversations,
  getState,
  loadTranscript,
  subscribe,
  type Conversation,
  type ConversationSummary,
  type LoadStatus,
} from "@/lib/conversations";

/**
 * The Vault | Conversation hooks
 * -----------------------------------------------------------------------------
 * The store's read side, for components. useSyncExternalStore rather than
 * useState so the sidebar and the chat page stay in step without a provider
 * between them.
 *
 * The store's snapshots are stable references replaced only on mutation, which
 * is what makes this safe: useSyncExternalStore compares by identity, and a
 * hook that derived a fresh object per read would re-render forever.
 */

/** Every conversation, most recently active first. Titles only, no messages. */
export function useConversations(): readonly ConversationSummary[] {
  return React.useSyncExternalStore(subscribe, getConversations, getConversations);
}

/**
 * Whether the list has arrived yet.
 *
 * Worth distinguishing from an empty list: "you have no conversations" and
 * "your conversations have not loaded" look identical in a sidebar and mean
 * opposite things.
 */
export function useConversationsStatus(): LoadStatus {
  return React.useSyncExternalStore(
    subscribe,
    () => getState().status,
    () => getState().status,
  );
}

/**
 * One conversation, or null in the draft state.
 *
 * Fetches the transcript on demand. The sidebar only ever needed titles, so
 * messages are loaded when a conversation is actually opened rather than
 * thirty transcripts at once on sign-in.
 */
export function useConversation(id: string | null): Conversation | null {
  const snapshot = React.useSyncExternalStore(subscribe, getState, getState);

  React.useEffect(() => {
    // A local id belongs to a conversation the server has not created yet.
    // Asking for its transcript would be a guaranteed 404.
    if (!id || id.startsWith("local_")) return;
    void loadTranscript(id);
  }, [id]);

  // Assembled from the snapshot rather than through the store's own lookup, so
  // the value this hook returns depends on something React can actually see.
  return React.useMemo(() => {
    if (!id) return null;
    const summary = snapshot.summaries.find((item) => item.id === id);
    if (!summary) return null;
    return { ...summary, messages: snapshot.transcripts[id] ?? [] };
  }, [id, snapshot]);
}
