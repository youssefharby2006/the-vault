/**
 * The Vault | Saved proposal persistence
 * -----------------------------------------------------------------------------
 * THIS FILE IS THE SEAM. It is the only place that knows where proposals are
 * kept. The store above it calls load and save, and nothing else touches
 * storage at all, which is what makes a move to a server endpoint a change to
 * one file plus an async path in the store.
 *
 * The shape is parsed by `parseStoredProposal` in proposal-api, so there is one
 * parser for a proposal rather than two that can drift.
 */

import { parseStoredProposal } from "@/lib/proposal-api";

import {
  byRecentActivity,
  titleForProposal,
  type SavedProposal,
} from "./types";

const STORAGE_KEY = "vault:proposals:v1";

/** Where a single in-progress proposal lived before proposals were sessions. */
const LEGACY_KEY = "vault:proposal:v1";

export interface ProposalRepository {
  load(): SavedProposal[];
  save(proposals: readonly SavedProposal[]): void;
  /**
   * Call back when something outside this window changes the stored data.
   *
   * Part of the interface rather than the store's business, because how you
   * notice an outside change is a property of where the data is kept.
   * Returns the unsubscribe.
   */
  watch(onChange: () => void): () => void;
}

export const localStorageRepository: ProposalRepository = {
  load() {
    const stored = read();
    const legacy = adoptLegacyDraft(stored);
    const all = legacy ? [legacy, ...stored] : stored;

    if (legacy) localStorageRepository.save(all);
    return [...all].sort(byRecentActivity);
  },

  watch(onChange) {
    const listener = (event: StorageEvent) => {
      // Fires in other windows only, never the one that wrote, so this cannot
      // loop. A null key means the whole store was cleared.
      if (event.key !== null && event.key !== STORAGE_KEY) return;
      onChange();
    };

    window.addEventListener("storage", listener);
    return () => {
      window.removeEventListener("storage", listener);
    };
  },

  save(proposals) {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(proposals));
    } catch {
      // Quota, or a locked-down profile. The session continues in memory;
      // losing the save is better than losing the turn that triggered it.
    }
  },
};

function read(): SavedProposal[] {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];

    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];

    return parsed
      .map(parseSaved)
      .filter((item): item is SavedProposal => item !== null);
  } catch {
    return [];
  }
}

/**
 * Carries the one unsaved draft from the previous build into the list.
 *
 * Proposals used to be a single record under their own key, overwritten by
 * whichever one was open. Somebody has one half-finished right now, and
 * shipping this without a migration would silently throw it away. It is read
 * once, added, and the old key removed, so this runs exactly once per browser.
 */
function adoptLegacyDraft(existing: readonly SavedProposal[]): SavedProposal | null {
  let raw: string | null = null;

  try {
    raw = window.localStorage.getItem(LEGACY_KEY);
  } catch {
    return null;
  }

  if (!raw) return null;

  try {
    window.localStorage.removeItem(LEGACY_KEY);
  } catch {
    // Unwritable storage. The duplicate check below keeps a second run from
    // adding it twice anyway.
  }

  let stored: ReturnType<typeof parseStoredProposal> = null;

  try {
    stored = parseStoredProposal(JSON.parse(raw));
  } catch {
    return null;
  }

  if (!stored) return null;
  if (existing.some((item) => item.id === stored.state.proposal_id)) return null;

  return {
    id: stored.state.proposal_id,
    title: titleForProposal(stored.state, stored.transcript),
    updatedAt: new Date().toISOString(),
    state: stored.state,
    transcript: stored.transcript,
  };
}

function parseSaved(value: unknown): SavedProposal | null {
  if (typeof value !== "object" || value === null) return null;

  const record = value as Record<string, unknown>;
  const stored = parseStoredProposal(record);
  if (!stored) return null;

  const id =
    typeof record.id === "string" && record.id
      ? record.id
      : stored.state.proposal_id;
  if (!id) return null;

  return {
    id,
    title:
      typeof record.title === "string" && record.title
        ? record.title
        : titleForProposal(stored.state, stored.transcript),
    updatedAt:
      typeof record.updatedAt === "string" && record.updatedAt
        ? record.updatedAt
        : new Date(0).toISOString(),
    state: stored.state,
    transcript: stored.transcript,
  };
}
