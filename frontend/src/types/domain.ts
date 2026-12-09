/**
 * The Vault | Domain contracts
 * -----------------------------------------------------------------------------
 * Types only. No implementation, no client, no backend assumption. These exist
 * so the design system can express product truths (an answer has an origin,
 * a citation resolves to a document, a task traces to a report section) without
 * committing to any transport, store, model or serving choice.
 *
 * Every field is optional-tolerant at the boundary: parsing lives in a future
 * data layer and must tolerate unknown fields rather than crash on shape drift.
 */

/* ------------------------------------------------------------------ IDENTITY */

/** Role claim carried on the session token. RBAC is not built in the MVP;
 *  the claim exists so enabling it later is a filter change, not a redesign. */
export type Role = "employee" | "admin";

export interface SessionUser {
  readonly id: string;
  readonly name: string;
  readonly email: string;
  readonly role: Role;
  readonly avatarUrl?: string;
}

/** Document sensitivity. Retrieval filters on this. Present from day one for
 *  the same forward-compatibility reason as the role claim. */
export type Sensitivity = "public" | "internal" | "restricted";

/* -------------------------------------------------------------- PROVENANCE */

/**
 * Where an answer came from. This is the single most important distinction in
 * the interface: internal answers are grounded in our own corpus, external
 * answers came from a sanitized public search and must look different, and
 * `withheld` is a first-class success state, not an error.
 */
export type AnswerOrigin = "internal" | "external" | "withheld";

/** Visual state a rendered answer can be in. `contested` means sources
 *  disagreed and both are shown; silent resolution is a defect. */
export type ProvenanceState = AnswerOrigin | "contested";

/** How the router decided. Surfaced in the UI so a consultant on a live call
 *  can see why they are looking at what they are looking at. */
export interface RoutingDecision {
  readonly origin: AnswerOrigin;
  /** Normalised 0 to 1. How this is computed is an open architecture question. */
  readonly confidence: number;
  readonly reason: string;
}

/* --------------------------------------------------------------- CITATIONS */

export interface Citation {
  /** Marker rendered inline, e.g. 1. Must resolve to a supplied chunk. */
  readonly marker: number;
  readonly documentTitle: string;
  /** Breadcrumb of headings, most general first. */
  readonly headingPath: readonly string[];
  readonly url?: string;
  readonly sourceName: string;
  readonly sensitivity?: Sensitivity;
  /** Present on external citations only. */
  readonly fetchedAt?: string;
  readonly snippet?: string;
}

/* ------------------------------------------------------------------ ANSWERS */

export interface Answer {
  readonly id: string;
  readonly question: string;
  readonly body: string;
  readonly state: ProvenanceState;
  readonly routing: RoutingDecision;
  readonly citations: readonly Citation[];
  readonly createdAt: string;
  /** Per-stage timings, rendered in the inspector. */
  readonly latencyMs?: Readonly<Record<string, number>>;
}

/* ------------------------------------------------- REPORT TASK EXTRACTION */

export type TaskPriority = "low" | "medium" | "high";
export type TaskReviewState = "pending" | "confirmed" | "discarded";

export interface ExtractedTask {
  readonly id: string;
  readonly title: string;
  readonly description: string;
  readonly priority: TaskPriority;
  /** The report section this was derived from. Never empty. */
  readonly sourceSection: string;
  readonly owner?: string;
  readonly dueDate?: string;
  readonly reviewState: TaskReviewState;
}

/* ---------------------------------------------------------------- INVENTORY */

export type IndexState = "indexed" | "changed" | "pending" | "soft-deleted";

export interface IndexedDocument {
  readonly id: string;
  readonly title: string;
  readonly sourceName: string;
  readonly url?: string;
  readonly sensitivity: Sensitivity;
  readonly state: IndexState;
  readonly chunkCount: number;
  readonly lastIndexedAt: string;
}

/* -------------------------------------------------------------------- MISC */

/** Async state shape used by every hook that will eventually load data. */
export type AsyncState<T> =
  | { readonly status: "idle" }
  | { readonly status: "loading" }
  | { readonly status: "success"; readonly data: T }
  | { readonly status: "error"; readonly error: string };
