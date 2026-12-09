import * as React from "react";

import {
  getProposals,
  subscribe,
  type SavedProposal,
} from "@/lib/proposals";

/**
 * The Vault | Saved proposal hooks
 * -----------------------------------------------------------------------------
 * The store's read side, for components. useSyncExternalStore rather than
 * useState so the rail and the builder stay in step without a provider between
 * them.
 */

/** Every saved proposal, most recently worked on first. */
export function useProposals(): SavedProposal[] {
  return React.useSyncExternalStore(subscribe, getProposals, getProposals);
}

/** One saved proposal, or null when starting a new one. */
export function useSavedProposal(id: string | null): SavedProposal | null {
  const proposals = useProposals();
  return React.useMemo(
    () => (id ? (proposals.find((item) => item.id === id) ?? null) : null),
    [proposals, id],
  );
}
