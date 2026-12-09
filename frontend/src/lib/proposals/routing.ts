/**
 * Where a proposal lives in the URL.
 *
 * A query parameter, for the same three reasons conversation selection is one:
 * the sidebar's active-state matcher already compares query strings, a proposal
 * becomes linkable, and it survives a reload without any state to restore.
 */
export function proposalPath(id: string): string {
  return `/build-proposal?p=${encodeURIComponent(id)}`;
}

/** The new-proposal route: the builder with nothing selected. */
export const NEW_PROPOSAL_PATH = "/build-proposal";
