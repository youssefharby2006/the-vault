/**
 * The Vault | Saved proposal store
 * -----------------------------------------------------------------------------
 * A module-level external store read through useSyncExternalStore, matching the
 * conversation store exactly. Two components read it, the rail and the builder,
 * and they stay in step because there is one store rather than because a
 * provider above them arranges it.
 *
 * The snapshot is a stable array reference replaced only on mutation.
 * useSyncExternalStore compares snapshots by identity, so returning a fresh
 * array on every read would loop forever.
 */

import type { ProposalState, TranscriptEntry } from "@/lib/proposal-api";

import { localStorageRepository } from "./repository";
import { byRecentActivity, titleForProposal, type SavedProposal } from "./types";

type Listener = () => void;

const listeners = new Set<Listener>();

let proposals: SavedProposal[] = localStorageRepository.load();

function announce() {
  listeners.forEach((listener) => {
    listener();
  });
}

/**
 * Two copies of one list, reconciled.
 *
 * Storage is shared with every other tab, and each tab writes the whole list
 * back. Without this, two tabs silently delete each other's proposals:
 * whichever saves last wins. Newer wins per proposal, which is what
 * `updatedAt` is for.
 *
 * `removed` is why this is not just a merge. A deleted proposal is still on
 * disk until the write lands, so merging without it would read the deletion
 * back and undo it.
 */
function reconcile(
  mine: readonly SavedProposal[],
  theirs: readonly SavedProposal[],
  removed: ReadonlySet<string> = new Set(),
): SavedProposal[] {
  const merged = new Map(theirs.map((item) => [item.id, item] as const));

  for (const item of mine) {
    const other = merged.get(item.id);
    if (!other || item.updatedAt >= other.updatedAt) merged.set(item.id, item);
  }

  for (const id of removed) merged.delete(id);

  return [...merged.values()].sort(byRecentActivity);
}

function commit(next: SavedProposal[], removed?: ReadonlySet<string>) {
  // Read before writing. What is on disk may include another tab's work.
  proposals = reconcile(next, localStorageRepository.load(), removed);
  localStorageRepository.save(proposals);
  announce();
}

// Another tab wrote. Take what it has without discarding what we have.
localStorageRepository.watch(() => {
  proposals = reconcile(proposals, localStorageRepository.load());
  announce();
});

/* ------------------------------------------------------------ read surface */

export function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getProposals(): SavedProposal[] {
  return proposals;
}

export function findProposal(id: string): SavedProposal | null {
  return proposals.find((item) => item.id === id) ?? null;
}

/* ----------------------------------------------------------- write surface */

/**
 * Writes a proposal, creating the record if this is the first time it has been
 * saved.
 *
 * One call rather than create-then-update, because the builder cannot usefully
 * tell the two apart: every turn produces a state that should survive a reload,
 * and the first one is only special in that nothing was there before. A
 * proposal comes into existence when the server gives it an id, which is what
 * keeps an untouched page out of the rail: an unstarted proposal is the absence
 * of a record, not an empty one.
 *
 * The title is recomputed on every save so a proposal is renamed by learning
 * who the client is, not by anyone typing a name.
 */
export function saveProposal(
  state: ProposalState,
  transcript: readonly TranscriptEntry[],
): SavedProposal {
  const record: SavedProposal = {
    id: state.proposal_id,
    title: titleForProposal(state, transcript),
    updatedAt: new Date().toISOString(),
    state,
    transcript,
  };

  commit([record, ...proposals.filter((item) => item.id !== record.id)]);
  return record;
}

export function deleteProposal(id: string): void {
  // Named as removed, so the merge does not read it back off disk.
  commit(
    proposals.filter((item) => item.id !== id),
    new Set([id]),
  );
}
