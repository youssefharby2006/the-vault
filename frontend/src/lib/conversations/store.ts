/**
 * The Vault | Conversation store
 * -----------------------------------------------------------------------------
 * A module-level external store read through useSyncExternalStore, as before.
 * What changed underneath it is where the data lives: the server, not
 * localStorage.
 *
 * The old repository.ts said the seam was not free, and it was right. Two costs
 * came with the move, and both are handled here rather than pushed into the
 * components:
 *
 *   1. **Loading is asynchronous.** The list arrives after first paint, so the
 *      store has a `status` and the sidebar can say "loading" instead of
 *      "you have no conversations", which is a different and much worse claim.
 *   2. **Ids are the server's.** A conversation and its messages exist locally
 *      for the moment between pressing send and the server answering. Those
 *      local ids are swapped for real ones when `/api/ask` reports them, which
 *      is what `adoptConversation` is for.
 *
 * Transcripts are cached per conversation and fetched on demand. The sidebar
 * needs titles; only the open conversation needs its messages.
 *
 * Snapshots are stable references replaced only on mutation, because
 * useSyncExternalStore compares by identity and a fresh object per read loops
 * forever.
 */

import {
  ConversationApiError,
  deleteConversation as apiDelete,
  fetchConversation,
  fetchConversations,
} from "./api";
import {
  byRecentActivity,
  newId,
  titleFromMessage,
  type ConversationMessage,
  type ConversationSummary,
} from "./types";

type Listener = () => void;

export type LoadStatus = "idle" | "loading" | "ready" | "error";

interface State {
  readonly status: LoadStatus;
  /** Every conversation, most recently active first. Titles only. */
  readonly summaries: readonly ConversationSummary[];
  /** Transcripts, by conversation id. Only the ones that have been opened. */
  readonly transcripts: Readonly<Record<string, readonly ConversationMessage[]>>;
}

const EMPTY: State = { status: "idle", summaries: [], transcripts: {} };

const listeners = new Set<Listener>();
let state: State = EMPTY;

function commit(next: State) {
  state = next;
  listeners.forEach((listener) => {
    listener();
  });
}

function withSummaries(next: readonly ConversationSummary[]): readonly ConversationSummary[] {
  return [...next].sort(byRecentActivity);
}

/** A copy of `record` without `key`. Copied rather than deleted from, because
 *  the state object is treated as immutable everywhere else in this file. */
function withoutKey<T>(
  record: Readonly<Record<string, T>>,
  key: string,
): Record<string, T> {
  return Object.fromEntries(
    Object.entries(record).filter(([existing]) => existing !== key),
  );
}

/* ------------------------------------------------------------ read surface */

export function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getState(): State {
  return state;
}

export function getConversations(): readonly ConversationSummary[] {
  return state.summaries;
}

/** Whether a conversation's transcript has been fetched. */
function hasTranscript(id: string): boolean {
  return id in state.transcripts;
}

/* ---------------------------------------------------------- load and clear */

/**
 * Fetch the conversation list.
 *
 * Called by the auth provider when a session appears, not at module load: at
 * module load there is nobody to fetch for, and the request would 401 on every
 * cold start.
 */
export async function loadConversations(): Promise<void> {
  commit({ ...state, status: "loading" });
  try {
    const summaries = await fetchConversations();
    commit({ ...state, status: "ready", summaries: withSummaries(summaries) });
  } catch (error) {
    if (error instanceof ConversationApiError && error.unauthenticated) {
      // Not an error state. The session ended, the auth provider is about to
      // notice, and the route guard will move them to sign-in.
      commit(EMPTY);
      return;
    }
    commit({ ...state, status: "error" });
  }
}

/**
 * Fetch one transcript, unless it is already held.
 *
 * `force` is for after a turn completes, when the cached copy is one message
 * behind the server's.
 */
export async function loadTranscript(id: string, { force = false } = {}): Promise<void> {
  if (!force && hasTranscript(id)) return;

  try {
    const conversation = await fetchConversation(id);
    if (!conversation) return;

    commit({
      ...state,
      summaries: withSummaries([
        // The server's title and timestamp are authoritative and may have moved
        // on since the list was fetched.
        ...state.summaries.filter((item) => item.id !== id),
        {
          id: conversation.id,
          title: conversation.title,
          updatedAt: conversation.updatedAt,
          messageCount: conversation.messages.length,
        },
      ]),
      transcripts: { ...state.transcripts, [id]: conversation.messages },
    });
  } catch (error) {
    if (error instanceof ConversationApiError && error.notFound) {
      // Deleted in another tab. Drop it rather than leaving a row that opens
      // to nothing.
      forget(id);
    }
    // Any other failure leaves the transcript unloaded. The chat page shows
    // what it has, which is the optimistic messages from this session.
  }
}

/** Drop everything. Called on sign-out, so the next person sees their own. */
export function clearConversations(): void {
  commit(EMPTY);
}

function forget(id: string) {
  commit({
    ...state,
    summaries: state.summaries.filter((item) => item.id !== id),
    transcripts: withoutKey(state.transcripts, id),
  });
}

/* ----------------------------------------------------------- write surface */

/**
 * Put a conversation and its first message on screen before the server has
 * heard about either.
 *
 * The id is local and temporary. `/api/ask` creates the real conversation and
 * reports its id, at which point `adoptConversation` swaps them. Doing it this
 * way rather than creating server-side first keeps the composer instant and
 * means an ask that never starts leaves no empty conversation behind.
 */
export function beginConversation(first: ConversationMessage): ConversationSummary {
  const summary: ConversationSummary = {
    id: newId("local"),
    title: titleFromMessage(first.body),
    updatedAt: new Date().toISOString(),
    messageCount: 1,
  };

  commit({
    ...state,
    summaries: withSummaries([summary, ...state.summaries]),
    transcripts: { ...state.transcripts, [summary.id]: [first] },
  });

  return summary;
}

/** Replace a local conversation id with the one the server assigned. */
export function adoptConversation(localId: string, serverId: string): void {
  if (localId === serverId) return;

  const messages = state.transcripts[localId] ?? [];

  commit({
    ...state,
    summaries: withSummaries(
      state.summaries.map((item) =>
        item.id === localId ? { ...item, id: serverId } : item,
      ),
    ),
    transcripts: { ...withoutKey(state.transcripts, localId), [serverId]: messages },
  });
}

/**
 * Show the title the server chose for a conversation.
 *
 * The server names a new conversation after the planner's reading of its
 * first question and stores it; this puts the same title in the sidebar
 * without waiting for the list to be fetched again.
 */
export function applyServerTitle(id: string, title: string): void {
  if (!state.summaries.some((item) => item.id === id)) return;

  commit({
    ...state,
    summaries: state.summaries.map((item) =>
      item.id === id ? { ...item, title } : item,
    ),
  });
}

/** Add a message to a conversation already on screen. */
export function appendMessage(id: string, message: ConversationMessage): void {
  const existing = state.transcripts[id];
  if (!existing) return;

  commit({
    ...state,
    summaries: withSummaries(
      state.summaries.map((item) =>
        item.id === id
          ? {
              ...item,
              updatedAt: new Date().toISOString(),
              messageCount: item.messageCount + 1,
            }
          : item,
      ),
    ),
    transcripts: { ...state.transcripts, [id]: [...existing, message] },
  });
}

/**
 * Delete, optimistically, and put it back if the server refuses.
 *
 * Returns false when the delete failed, so the caller can say so. A row that
 * vanishes and silently returns on the next reload is the worst of both.
 */
export async function deleteConversation(id: string): Promise<boolean> {
  const previous = state;
  forget(id);

  try {
    await apiDelete(id);
    return true;
  } catch (error) {
    // Already gone on the server is the outcome that was asked for.
    if (error instanceof ConversationApiError && error.notFound) return true;
    commit(previous);
    return false;
  }
}

export { newId } from "./types";
