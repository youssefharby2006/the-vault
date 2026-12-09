/**
 * The Vault | Saved proposal model
 * -----------------------------------------------------------------------------
 * Plain data. No React, no storage, no transport.
 *
 * A proposal is a session, the same way a conversation is: it is started, added
 * to over days, put down, and picked up again. It is kept in its own store
 * rather than in the conversation store because it is a different thing, with
 * its own end state (a written document) and its own lifecycle.
 *
 * The record's id is the server's `proposal_id`. There is no second identifier
 * to keep in step, and a saved record and the state inside it can never come
 * apart.
 */

import type { ProposalState, TranscriptEntry } from "@/lib/proposal-api";

export interface SavedProposal {
  /** The server's proposal_id. */
  readonly id: string;
  readonly title: string;
  /** ISO string. Sort key for the rail: most recently worked on first. */
  readonly updatedAt: string;
  readonly state: ProposalState;
  readonly transcript: readonly TranscriptEntry[];
}

/** Most recently worked on first. */
export function byRecentActivity(a: SavedProposal, b: SavedProposal): number {
  return b.updatedAt.localeCompare(a.updatedAt);
}

/**
 * A name for the rail.
 *
 * The client is the right answer when it is known, because that is how a
 * consultant with four proposals open thinks about which is which. Before the
 * client is known the first thing the person typed is the best available label,
 * and an unnamed proposal says so rather than showing an id.
 *
 * Recomputed on every save rather than fixed at creation, so a proposal that
 * starts as "Migrate two portals" becomes the client's name the moment the
 * client is established.
 */
export function titleForProposal(
  state: ProposalState,
  transcript: readonly TranscriptEntry[],
): string {
  const client = state.facts.find((fact) => fact.slot_id === "client");
  if (client?.value.trim()) return shorten(client.value);

  const firstSaid = transcript.find((entry) => entry.author === "user");
  if (firstSaid?.text.trim()) return shorten(firstSaid.text);

  return "Untitled proposal";
}

/** One line, no longer than the rail can show. */
function shorten(value: string): string {
  const flat = value.replace(/\s+/g, " ").trim();
  const limit = 42;
  if (flat.length <= limit) return flat;

  const head = flat.slice(0, limit);
  const lastSpace = head.lastIndexOf(" ");
  // A single word longer than the limit has no boundary to cut on.
  const cut = lastSpace > limit * 0.5 ? head.slice(0, lastSpace) : head;
  return `${cut.replace(/[\s.,;:!?\-–—]+$/u, "")}…`;
}
