/**
 * The Vault | Proposal builder client
 * -----------------------------------------------------------------------------
 * The server holds nothing between turns, so this file holds it instead. The
 * whole `ProposalState` goes up with every request and comes back changed, and
 * the browser is where it lives in between.
 *
 * That is a deliberate design decision rather than a convenience: it is what
 * lets the sanitization registry die with each request on the server, which is
 * the property the whole privacy design rests on. See ADR-002.
 *
 * Two consequences to know about while reading this file:
 *
 *   Values in the state are real names, not placeholders. Substitution happens
 *   on the server on the way to a model and is undone before the response is
 *   written, so what arrives here is what a person reads.
 *
 *   The state must round-trip unchanged. Anything this client invents, the
 *   server refuses: commitment flags, fact ids and core slots are all rebuilt
 *   server-side rather than trusted, so editing them here achieves nothing.
 *
 * Not SSE. A turn is one model call producing a structure, so there is nothing
 * to stream. Section generation is the stage that will stream, and it is not
 * built yet.
 */

import { csrfToken, mutationHeaders } from "@/lib/auth/api";
import {
  API_BASE,
  isRecord,
  parseSseEvent,
  type ParsedSseEvent,
} from "@/lib/api";

/* ------------------------------------------------------------------ the state */

export type FactOrigin =
  | "from_document"
  | "from_user"
  | "from_vault"
  | "model_assumed";

export type SlotStatus = "empty" | "answered" | "deferred" | "dismissed";

export interface ProposalFact {
  readonly fact_id: string;
  readonly slot_id: string;
  readonly value: string;
  readonly origin: FactOrigin;
  /** "p. 3", "turn 4", or a citation. Absent only on a model assumption. */
  readonly evidence: string | null;
  readonly confirmed: boolean;
  readonly commitment: boolean;
}

export interface ProposalSlot {
  readonly slot_id: string;
  readonly label: string;
  readonly kind: "core" | "derived";
  readonly required: boolean;
  readonly commitment: boolean;
  readonly question: string;
  readonly hint: string;
  readonly parent: string | null;
  readonly prompted_by: string | null;
  readonly override: "deferred" | "dismissed" | null;
  /** Vault may propose an answer for this slot. Set by the server catalogue. */
  readonly draftable: boolean;
  /** The wizard has put this question. The precondition for drafting. */
  readonly asked: boolean;
}

export interface ProposalBriefRef {
  readonly document_id: string;
  readonly name: string;
  readonly file_type: string;
  readonly segments: number;
  readonly facts_found: number;
}

export interface ProposalQuestion {
  readonly slot_id: string;
  readonly text: string;
}

export interface ProposalFailure {
  readonly name: string;
  readonly stage: string;
  readonly error: string;
}

/** Opaque to this client beyond the fields it renders. Sent back verbatim. */
export interface ProposalState {
  readonly proposal_id: string;
  readonly turn: number;
  readonly slots: readonly ProposalSlot[];
  readonly facts: readonly ProposalFact[];
  readonly brief: readonly ProposalBriefRef[];
  readonly failures: readonly ProposalFailure[];
  readonly known_entities: readonly { text: string; kind: string }[];
  readonly pending_questions: readonly ProposalQuestion[];
}

export interface ProposalProgress {
  readonly answered: number;
  readonly total: number;
  readonly blocking: readonly string[];
  readonly recommended_gaps: readonly string[];
  /** Asked, unanswered, and allowed. The "let Vault draft this" list. */
  readonly draftable: readonly string[];
  readonly plan_ready: boolean;
  readonly can_export: boolean;
}

export interface TurnResponse {
  readonly state: ProposalState;
  readonly questions: readonly ProposalQuestion[];
  readonly progress: ProposalProgress;
  readonly latencyMs: number;
}

/* -------------------------------------------------------------- the transport */

export class ProposalError extends Error {
  /** The state as it was before the failed turn, when the server sent it back.
   *  A failed turn costs the turn, not the proposal. */
  readonly state?: ProposalState;

  constructor(message: string, state?: ProposalState) {
    super(message);
    this.name = "ProposalError";
    this.state = state;
  }
}

/** Open a proposal, with or without a brief. */
export async function startProposal(
  files: readonly File[],
  message: string,
  signal?: AbortSignal,
): Promise<TurnResponse> {
  const form = new FormData();
  for (const file of files) form.append("files", file);
  form.append("message", message);

  return request(`${API_BASE}/proposal/start`, { method: "POST", body: form }, signal);
}

/** Answer, and get the next questions. */
export async function takeTurn(
  state: ProposalState,
  message: string,
  signal?: AbortSignal,
): Promise<TurnResponse> {
  return request(
    `${API_BASE}/proposal/turn`,
    {
      method: "POST",
      credentials: "same-origin",
      headers: mutationHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ state, message }),
    },
    signal,
  );
}

async function request(
  url: string,
  init: RequestInit,
  signal?: AbortSignal,
): Promise<TurnResponse> {
  let response: Response;

  try {
    // The session cookie and its CSRF echo: every endpoint is signed-in only.
    const headers = new Headers(init.headers);
    headers.set("X-CSRF-Token", csrfToken());
    response = await fetch(url, { ...init, headers, credentials: "same-origin", signal });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ProposalError("Could not reach the server.");
  }

  const data: unknown = await response.json().catch(() => null);

  if (!response.ok) {
    // The server returns the unchanged state on a failed turn so the browser
    // can retry from exactly where it was rather than losing the proposal.
    throw new ProposalError(
      isRecord(data) && typeof data.error === "string"
        ? data.error
        : `The request failed with status ${String(response.status)}.`,
      isRecord(data) ? parseState(data.state) ?? undefined : undefined,
    );
  }

  const parsed = parseTurn(data);
  if (!parsed) throw new ProposalError("The server sent something unreadable.");
  return parsed;
}

/* ---------------------------------------------------------------- reading it */

function parseTurn(data: unknown): TurnResponse | null {
  if (!isRecord(data)) return null;

  const state = parseState(data.state);
  if (!state) return null;

  const latency = isRecord(data.latency_ms) ? data.latency_ms.total : undefined;

  return {
    state,
    questions: parseQuestions(data.questions),
    progress: parseProgress(data.progress),
    latencyMs: typeof latency === "number" ? latency : 0,
  };
}

/**
 * The state, read defensively but kept whole.
 *
 * Unknown fields are preserved rather than dropped: this object goes straight
 * back to the server on the next turn, and a client that silently discarded a
 * field the server added would break the proposal in a way nobody could see.
 * Only the fields rendered here are validated.
 */
function parseState(value: unknown): ProposalState | null {
  if (!isRecord(value)) return null;
  if (typeof value.proposal_id !== "string" || !value.proposal_id) return null;

  return {
    ...(value as unknown as ProposalState),
    turn: num(value.turn),
    slots: parseSlots(value.slots),
    facts: parseFacts(value.facts),
    brief: parseBrief(value.brief),
    failures: parseFailures(value.failures),
    known_entities: Array.isArray(value.known_entities)
      ? (value.known_entities as { text: string; kind: string }[])
      : [],
    pending_questions: parseQuestions(value.pending_questions),
  };
}

function parseProgress(value: unknown): ProposalProgress {
  const progress = isRecord(value) ? value : {};

  return {
    answered: num(progress.answered),
    total: num(progress.total),
    blocking: strings(progress.blocking),
    recommended_gaps: strings(progress.recommended_gaps),
    draftable: strings(progress.draftable),
    plan_ready: progress.plan_ready === true,
    can_export: progress.can_export === true,
  };
}

function parseSlots(value: unknown): ProposalSlot[] {
  return arr(value)
    .map((entry): ProposalSlot | null => {
      if (!isRecord(entry)) return null;
      if (typeof entry.slot_id !== "string" || typeof entry.label !== "string") {
        return null;
      }

      return {
        slot_id: entry.slot_id,
        label: entry.label,
        kind: entry.kind === "derived" ? "derived" : "core",
        required: entry.required === true,
        commitment: entry.commitment === true,
        question: str(entry.question),
        hint: str(entry.hint),
        parent: typeof entry.parent === "string" ? entry.parent : null,
        prompted_by:
          typeof entry.prompted_by === "string" ? entry.prompted_by : null,
        override:
          entry.override === "deferred" || entry.override === "dismissed"
            ? entry.override
            : null,
        draftable: entry.draftable === true,
        asked: entry.asked === true,
      };
    })
    .filter((slot): slot is ProposalSlot => slot !== null);
}

function parseFacts(value: unknown): ProposalFact[] {
  const origins = new Set<FactOrigin>([
    "from_document",
    "from_user",
    "from_vault",
    "model_assumed",
  ]);

  return arr(value)
    .map((entry): ProposalFact | null => {
      if (!isRecord(entry)) return null;
      if (
        typeof entry.fact_id !== "string" ||
        typeof entry.slot_id !== "string" ||
        typeof entry.value !== "string"
      ) {
        return null;
      }

      const origin = entry.origin as FactOrigin;

      return {
        fact_id: entry.fact_id,
        slot_id: entry.slot_id,
        value: entry.value,
        origin: origins.has(origin) ? origin : "from_user",
        evidence: typeof entry.evidence === "string" ? entry.evidence : null,
        confirmed: entry.confirmed === true,
        commitment: entry.commitment === true,
      };
    })
    .filter((fact): fact is ProposalFact => fact !== null);
}

function parseBrief(value: unknown): ProposalBriefRef[] {
  return arr(value)
    .map((entry): ProposalBriefRef | null =>
      isRecord(entry) &&
      typeof entry.document_id === "string" &&
      typeof entry.name === "string"
        ? {
            document_id: entry.document_id,
            name: entry.name,
            file_type: str(entry.file_type),
            segments: num(entry.segments),
            facts_found: num(entry.facts_found),
          }
        : null,
    )
    .filter((ref): ref is ProposalBriefRef => ref !== null);
}

function parseFailures(value: unknown): ProposalFailure[] {
  return arr(value)
    .map((entry): ProposalFailure | null =>
      isRecord(entry) && typeof entry.name === "string"
        ? {
            name: entry.name,
            stage: str(entry.stage) || "unknown",
            error: str(entry.error),
          }
        : null,
    )
    .filter((failure): failure is ProposalFailure => failure !== null);
}

function parseQuestions(value: unknown): ProposalQuestion[] {
  return arr(value)
    .map((entry): ProposalQuestion | null =>
      isRecord(entry) &&
      typeof entry.slot_id === "string" &&
      typeof entry.text === "string" &&
      entry.text.trim()
        ? { slot_id: entry.slot_id, text: entry.text }
        : null,
    )
    .filter((question): question is ProposalQuestion => question !== null);
}

/* --------------------------------------------------------------- drafting */

export type ClaimVerdict = "supported" | "contradicted" | "unsettled";

export interface DraftClaim {
  readonly claim: string;
  readonly verdict: ClaimVerdict;
  readonly evidence: readonly { source: string; title: string; url: string | null }[];
}

/**
 * What Vault proposed for one slot, and what checking it found.
 *
 * `claims` includes the contradicted ones on purpose. A statement that was
 * dropped because the evidence disagreed is the most useful thing this screen
 * can show: it is the difference between a proposal that was checked and one
 * that merely sounds confident.
 */
export interface DraftOutcome {
  readonly slot_id: string;
  readonly refused: string | null;
  readonly facts: readonly { fact_id: string; value: string }[];
  readonly claims: readonly DraftClaim[];
  readonly unsettled: readonly string[];
}

export interface DraftResponse {
  readonly state: ProposalState;
  readonly draft: DraftOutcome;
  readonly progress: ProposalProgress;
}

export async function draftSlot(
  state: ProposalState,
  slotId: string,
  signal?: AbortSignal,
): Promise<DraftResponse> {
  const data = await post(
    `${API_BASE}/proposal/draft`,
    { state, slot_id: slotId },
    signal,
  );

  const parsed = parseState(data.state);
  if (!parsed) throw new ProposalError("The server sent something unreadable.");

  return {
    state: parsed,
    draft: parseDraft(data.draft),
    progress: parseProgress(data.progress),
  };
}

/** One draft outcome, read defensively. Shared by the response and storage. */
function parseDraft(value: unknown): DraftOutcome {
  const draft = isRecord(value) ? value : {};

  return {
    slot_id: str(draft.slot_id),
    refused: typeof draft.refused === "string" ? draft.refused : null,
    facts: arr(draft.facts)
        .map((entry) =>
          isRecord(entry) &&
          typeof entry.fact_id === "string" &&
          typeof entry.value === "string"
            ? { fact_id: entry.fact_id, value: entry.value }
            : null,
        )
        .filter((entry) => entry !== null),
      claims: arr(draft.claims)
        .map((entry): DraftClaim | null => {
          if (!isRecord(entry) || typeof entry.claim !== "string") return null;
          const verdict = entry.verdict;
          return {
            claim: entry.claim,
            verdict:
              verdict === "supported" || verdict === "contradicted"
                ? verdict
                : "unsettled",
            evidence: arr(entry.evidence)
              .map((item) =>
                isRecord(item) && typeof item.title === "string"
                  ? {
                      source: str(item.source) || "internal",
                      title: item.title,
                      url: typeof item.url === "string" ? item.url : null,
                    }
                  : null,
              )
              .filter((item) => item !== null),
          };
        })
        .filter((entry): entry is DraftClaim => entry !== null),
    unsettled: strings(draft.unsettled),
  };
}

/* ------------------------------------------------------------------- plan */

export type RiskSeverity = "high" | "medium" | "low";

export interface PlanRisk {
  readonly kind: string;
  readonly severity: RiskSeverity;
  readonly summary: string;
  readonly suggestion: string;
  readonly slot_ids: readonly string[];
  readonly fact_ids: readonly string[];
}

export interface PlanEntry {
  readonly slot_id: string;
  readonly label: string;
  readonly status: SlotStatus;
  readonly commitment: boolean;
  /** Every value here came from Vault and nobody has read it. */
  readonly all_unread: boolean;
  readonly facts: readonly ProposalFact[];
}

export interface ProposalPlan {
  readonly entries: readonly PlanEntry[];
  readonly risks: readonly PlanRisk[];
  readonly blocking: readonly string[];
  readonly recommended: readonly string[];
  readonly draftable: readonly string[];
  readonly unread: readonly string[];
  /** Everything required is answered. */
  readonly ready: boolean;
  /** Everything Vault wrote has been read. A different question. */
  readonly exportable: boolean;
}

export async function fetchPlan(
  state: ProposalState,
  signal?: AbortSignal,
): Promise<ProposalPlan> {
  const data = await post(`${API_BASE}/proposal/plan`, { state }, signal);
  const plan = isRecord(data.plan) ? data.plan : {};

  return {
    entries: arr(plan.entries)
      .map((entry): PlanEntry | null => {
        if (!isRecord(entry) || typeof entry.slot_id !== "string") return null;
        return {
          slot_id: entry.slot_id,
          label: str(entry.label) || entry.slot_id,
          status:
            entry.status === "answered" ||
            entry.status === "deferred" ||
            entry.status === "dismissed"
              ? entry.status
              : "empty",
          commitment: entry.commitment === true,
          all_unread: entry.all_unread === true,
          facts: parseFacts(entry.facts),
        };
      })
      .filter((entry): entry is PlanEntry => entry !== null),
    risks: arr(plan.risks)
      .map((entry): PlanRisk | null => {
        if (!isRecord(entry) || typeof entry.summary !== "string") return null;
        const severity = entry.severity;
        return {
          kind: str(entry.kind) || "risk",
          severity:
            severity === "high" || severity === "low" ? severity : "medium",
          summary: entry.summary,
          suggestion: str(entry.suggestion),
          slot_ids: strings(entry.slot_ids),
          fact_ids: strings(entry.fact_ids),
        };
      })
      .filter((entry): entry is PlanRisk => entry !== null),
    blocking: strings(plan.blocking),
    recommended: strings(plan.recommended),
    draftable: strings(plan.draftable),
    unread: strings(plan.unread),
    ready: plan.ready === true,
    exportable: plan.exportable === true,
  };
}

/**
 * Mark a drafted value as read.
 *
 * Done here rather than through an endpoint, because confirming is a person
 * acting in their own browser and the state is already theirs to hold. The
 * server reads `confirmed` back off the wire the same way it reads a deferral:
 * a decision, not a privilege. What it will not read back is the origin or the
 * commitment flag, so confirming cannot be used to make something binding
 * disappear.
 */
/**
 * Record that the consultant deferred or dismissed a slot, or changed their
 * mind about it.
 *
 * A decision, not a privilege, so it travels on the state the same way
 * confirming a fact does. The server accepts `override` off the wire for
 * exactly that reason and rebuilds everything else about a core slot from its
 * own catalogue, so this cannot be used to make a slot stop being required or
 * stop being binding.
 *
 * `null` clears it: "actually, I will answer that after all".
 */
export function setSlotOverride(
  state: ProposalState,
  slotId: string,
  override: "deferred" | "dismissed" | null,
): ProposalState {
  return {
    ...state,
    slots: state.slots.map((slot) =>
      slot.slot_id === slotId ? { ...slot, override } : slot,
    ),
  };
}

export function confirmFact(
  state: ProposalState,
  factId: string,
): ProposalState {
  return {
    ...state,
    facts: state.facts.map((fact) =>
      fact.fact_id === factId ? { ...fact, confirmed: true } : fact,
    ),
  };
}

/* ------------------------------------------------------------- generation */

export interface ProposalSection {
  readonly section_id: string;
  readonly number: number;
  readonly title: string;
  readonly shape: "prose" | "bullets" | "table";
  readonly body: string;
  /** Figures in the prose that appear nowhere in the ledger. */
  readonly untraceable: readonly string[];
  readonly shape_mismatch: boolean;
  readonly status: "ok" | "failed";
  readonly error: string | null;
}

export interface GenerationCallbacks {
  /** The sections about to be written, in generation order. */
  onPlan: (sections: readonly { section_id: string; title: string }[]) => void;
  onSectionStart: (sectionId: string, title: string) => void;
  /** Fired as a section is written. Liveness, not the answer. */
  onToken: (sectionId: string, text: string) => void;
  onSection: (section: ProposalSection) => void;
  onDone: (sections: readonly ProposalSection[]) => void;
  onError: (message: string) => void;
}

/**
 * Write the proposal, streaming.
 *
 * The one proposal call that streams. A turn produced a structure and had
 * nothing to show while it ran; this is a dozen model calls producing text, and
 * on the local backend that is minutes. The tokens are shown as they arrive so
 * the wait is legible, and the finished section replaces them.
 *
 * `only` regenerates a subset. Passing the stale set after a fact changes is
 * the whole point of the dependency map.
 */
export async function generateProposal(
  state: ProposalState,
  callbacks: GenerationCallbacks,
  only?: readonly string[],
  signal?: AbortSignal,
  /** Rewrite instructions from the edit loop, one per section. */
  notes?: Readonly<Record<string, string>>,
): Promise<void> {
  let response: Response;

  try {
    response = await fetch(`${API_BASE}/proposal/generate`, {
      method: "POST",
      credentials: "same-origin",
      headers: mutationHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        state,
        ...(only ? { only } : {}),
        ...(notes ? { notes } : {}),
      }),
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    callbacks.onError("Could not reach the server.");
    return;
  }

  if (!response.ok || !response.body) {
    const data: unknown = await response.json().catch(() => null);
    callbacks.onError(
      isRecord(data) && typeof data.error === "string"
        ? data.error
        : `Generation failed with status ${String(response.status)}.`,
    );
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  for (;;) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });

    const blocks = buffer.split(/\r?\n\r?\n/);
    buffer = blocks.pop() ?? "";

    for (const block of blocks) {
      const event = parseSseEvent(block);
      if (!event) continue;
      if (dispatchGeneration(event, callbacks)) {
        await reader.cancel();
        return;
      }
    }

    if (done) break;
  }

  callbacks.onError("Generation ended before it finished.");
}

function dispatchGeneration(
  event: ParsedSseEvent,
  callbacks: GenerationCallbacks,
): boolean {
  if (!isRecord(event.data)) return false;

  switch (event.event) {
    case "plan": {
      callbacks.onPlan(
        arr(event.data.sections)
          .map((entry) =>
            isRecord(entry) &&
            typeof entry.section_id === "string" &&
            typeof entry.title === "string"
              ? { section_id: entry.section_id, title: entry.title }
              : null,
          )
          .filter((entry) => entry !== null),
      );
      return false;
    }

    case "section_start": {
      const { section_id, title } = event.data;
      if (typeof section_id === "string" && typeof title === "string") {
        callbacks.onSectionStart(section_id, title);
      }
      return false;
    }

    case "token": {
      const { section_id, text } = event.data;
      if (typeof section_id === "string" && typeof text === "string") {
        callbacks.onToken(section_id, text);
      }
      return false;
    }

    case "section": {
      const section = parseSection(event.data);
      if (section) callbacks.onSection(section);
      return false;
    }

    case "done": {
      callbacks.onDone(
        arr(event.data.sections)
          .map(parseSection)
          .filter((section): section is ProposalSection => section !== null),
      );
      return true;
    }

    case "error": {
      const { message } = event.data;
      callbacks.onError(
        typeof message === "string" ? message : "Generation failed.",
      );
      return true;
    }

    default:
      return false;
  }
}

function parseSection(value: unknown): ProposalSection | null {
  if (!isRecord(value)) return null;
  if (typeof value.section_id !== "string" || typeof value.title !== "string") {
    return null;
  }

  const shape = value.shape;

  return {
    section_id: value.section_id,
    number: num(value.number),
    title: value.title,
    shape: shape === "bullets" || shape === "table" ? shape : "prose",
    body: str(value.body),
    untraceable: strings(value.untraceable),
    shape_mismatch: value.shape_mismatch === true,
    status: value.status === "failed" ? "failed" : "ok",
    error: typeof value.error === "string" ? value.error : null,
  };
}

/**
 * Which sections a fact change invalidates.
 *
 * The dependency map, duplicated here so the browser can say "3 sections will
 * be regenerated" before asking the server to do it. The server owns the real
 * copy; this one only decides what to warn about and what to pass as `only`.
 */
const SECTION_DEPENDENCIES: Record<string, readonly string[]> = {
  understanding: ["client", "current_situation", "objective"],
  objectives: ["objective", "success_criteria"],
  proposed_solution: ["proposed_solution", "scope"],
  scope_of_work: ["scope", "exclusions"],
  deliverables: ["deliverables"],
  approach: ["proposed_solution", "timeline", "scope"],
  timeline: ["timeline", "scope", "deliverables"],
  assumptions: ["assumptions"],
  out_of_scope: ["exclusions"],
  pricing: ["pricing", "scope", "timeline"],
};

/** Always stale: they read the whole document rather than a slot. */
const READS_EVERYTHING = ["executive_summary", "next_steps"] as const;

export function staleSections(changedSlotIds: readonly string[]): string[] {
  if (changedSlotIds.length === 0) return [];

  const changed = new Set(changedSlotIds);
  const stale = Object.entries(SECTION_DEPENDENCIES)
    .filter(([, slots]) => slots.some((slot) => changed.has(slot)))
    .map(([sectionId]) => sectionId);

  return [...stale, ...READS_EVERYTHING];
}

/* -------------------------------------------------------------------- post */

async function post(
  url: string,
  body: unknown,
  signal?: AbortSignal,
): Promise<Record<string, unknown>> {
  let response: Response;

  try {
    response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: mutationHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ProposalError("Could not reach the server.");
  }

  const data: unknown = await response.json().catch(() => null);

  if (!response.ok) {
    throw new ProposalError(
      isRecord(data) && typeof data.error === "string"
        ? data.error
        : `The request failed with status ${String(response.status)}.`,
      isRecord(data) ? (parseState(data.state) ?? undefined) : undefined,
    );
  }

  if (!isRecord(data)) throw new ProposalError("The server sent nothing usable.");
  return data;
}

/* --------------------------------------------------------------- derived view */

/**
 * Slot status, computed the same way the server computes it.
 *
 * Duplicated on purpose rather than sent down as a field. It is derived from
 * the facts, and a stored copy is a second truth that can drift; deriving it in
 * both places from the same rule cannot.
 */
export function statusOf(
  slot: ProposalSlot,
  facts: readonly ProposalFact[],
): SlotStatus {
  if (slot.override) return slot.override;
  return facts.some((fact) => fact.slot_id === slot.slot_id)
    ? "answered"
    : "empty";
}

export function factsFor(
  slotId: string,
  facts: readonly ProposalFact[],
): ProposalFact[] {
  return facts.filter((fact) => fact.slot_id === slotId);
}

/**
 * Which slots Vault may be asked to draft, derived the same way the server
 * derives it: allowed by the catalogue, asked, and not answered.
 *
 * Duplicated rather than only taken from `progress` because a draft restored
 * from storage has no progress until the next turn, and a consultant coming
 * back to yesterday's proposal should not have to answer one more question
 * before the offer reappears. The server still decides: it refuses anything
 * outside its own list, so this is what to show rather than what is allowed.
 */
export function isPlanReady(state: ProposalState): boolean {
  return blockingSlotIds(state).length === 0;
}

/**
 * Required slots with no answer and no decision against them.
 *
 * Derived here for the same reason `draftableSlotIds` is: a draft restored
 * from storage has no `progress` until the next turn, and a consultant coming
 * back to yesterday's proposal should not have to answer one more question
 * before the actions reappear. The server still owns the rule and refuses
 * anything it disagrees with.
 */
export function blockingSlotIds(state: ProposalState): string[] {
  return state.slots
    .filter(
      (slot) =>
        slot.kind === "core" &&
        slot.required &&
        statusOf(slot, state.facts) === "empty",
    )
    .map((slot) => slot.slot_id);
}

export function draftableSlotIds(state: ProposalState): string[] {
  return state.slots
    .filter(
      (slot) =>
        slot.draftable &&
        slot.asked &&
        ["empty", "deferred"].includes(statusOf(slot, state.facts)),
    )
    .map((slot) => slot.slot_id);
}

/* ------------------------------------------------------------- self-review */

/**
 * The written proposal as one piece of plain text.
 *
 * For sending the draft through the review pipeline, which reads files. Plain
 * text rather than the exported Word file on purpose, and for two reasons.
 *
 * The reviewer reads content, not formatting, so the file format contributes
 * nothing and a docx round-trip only adds ways to lose a table.
 *
 * More importantly, the export gate must not apply here. Checking a draft
 * before confirming what Vault wrote for you is exactly the moment self-review
 * is worth running, and routing it through the endpoint that refuses
 * unconfirmed values would have made the check unavailable precisely when it
 * is most useful.
 */
export function asPlainText(sections: readonly ProposalSection[]): string {
  return [...sections]
    .sort((a, b) => a.number - b.number)
    .filter((section) => section.status === "ok" && section.body.trim())
    .map((section) => `# ${section.title}\n\n${section.body.trim()}`)
    .join("\n\n");
}

/* -------------------------------------------------------------- edit loop */

/**
 * What one editing instruction turns out to mean.
 *
 * Three shapes, because the difference matters to the person: changing a fact
 * rewrites every section that reads it, changing wording rewrites one, and an
 * instruction that named neither comes back as a question rather than a guess.
 */
export type EditOutcome =
  | {
      readonly kind: "fact";
      readonly slotId: string;
      readonly value: string;
      readonly origin: FactOrigin;
      /** Figures the model introduced that the instruction did not contain. */
      readonly invented: readonly string[];
      readonly needsConfirmation: boolean;
      readonly stale: readonly string[];
      /** The ledger with the change already applied. Not yet written. */
      readonly state: ProposalState;
    }
  | {
      readonly kind: "prose";
      readonly sectionId: string;
      readonly note: string;
      readonly stale: readonly string[];
      readonly state: ProposalState;
    }
  | { readonly kind: "unclear"; readonly reason: string };

/**
 * Ask what an instruction would do. Deliberately does not do it.
 *
 * Rewriting three sections is minutes on this hardware, so the person sees
 * what it costs and agrees before it starts.
 */
export async function editProposal(
  state: ProposalState,
  instruction: string,
  written: readonly string[],
  signal?: AbortSignal,
): Promise<EditOutcome> {
  const data = await post(
    `${API_BASE}/proposal/edit`,
    { state, instruction, written },
    signal,
  );

  if (data.kind === "fact") {
    const next = parseState(data.state);
    if (!next) throw new ProposalError("The server sent nothing usable.");

    return {
      kind: "fact",
      slotId: str(data.slot_id),
      value: str(data.value),
      origin: isOrigin(data.origin) ? data.origin : "model_assumed",
      invented: strings(data.invented),
      needsConfirmation: data.needs_confirmation === true,
      stale: strings(data.stale),
      state: next,
    };
  }

  if (data.kind === "prose") {
    const next = parseState(data.state);
    if (!next) throw new ProposalError("The server sent nothing usable.");

    return {
      kind: "prose",
      sectionId: str(data.section_id),
      note: str(data.note),
      stale: strings(data.stale),
      state: next,
    };
  }

  return {
    kind: "unclear",
    reason:
      typeof data.reason === "string" && data.reason.trim()
        ? data.reason
        : "Say which part to change, and what it should say.",
  };
}

const ORIGINS: readonly string[] = [
  "from_document",
  "from_user",
  "from_vault",
  "model_assumed",
];

function isOrigin(value: unknown): value is FactOrigin {
  return typeof value === "string" && ORIGINS.includes(value);
}

/* ------------------------------------------------------------------ export */

/**
 * Values Vault drafted that nobody has read.
 *
 * The export gate, derived here the same way the server derives it, for the
 * same reason `isPlanReady` is: the browser holds the state, and a `progress`
 * snapshot from before the last confirmation is stale. The server still owns
 * the decision and refuses a request it disagrees with; this only decides what
 * to show and what to say.
 */
export function unconfirmedFacts(state: ProposalState): ProposalFact[] {
  return state.facts.filter(
    (fact) => fact.origin === "model_assumed" && !fact.confirmed,
  );
}

export function canExport(state: ProposalState): boolean {
  return unconfirmedFacts(state).length === 0;
}

/**
 * The sections as last written, from the transcript rather than from memory.
 *
 * Generation puts its result in a transcript row, so this is what survives a
 * reload: a consultant who wrote the proposal yesterday can download it today
 * without generating it again.
 */
export function writtenSections(
  transcript: readonly TranscriptEntry[],
): readonly ProposalSection[] {
  for (let index = transcript.length - 1; index >= 0; index -= 1) {
    const sections = transcript[index]?.sections;
    if (sections && sections.length > 0) return sections;
  }
  return [];
}

export interface ExportedFile {
  readonly blob: Blob;
  readonly filename: string;
}

/**
 * Ask the server for the proposal as a file.
 *
 * The only proposal call that comes back as bytes rather than JSON, so it does
 * its own reading instead of going through `request`. A refusal still arrives
 * as JSON, which is what the content-type check below is for: a 409 carries
 * the reason, and the reason is the thing worth showing.
 *
 * `annotated` asks for the internal copy: every value with its origin, and the
 * untraceable figures marked. Never the default.
 */
export async function exportProposal(
  state: ProposalState,
  sections: readonly ProposalSection[],
  options: { annotated?: boolean } = {},
  signal?: AbortSignal,
): Promise<ExportedFile> {
  let response: Response;

  try {
    response = await fetch(`${API_BASE}/proposal/export`, {
      method: "POST",
      credentials: "same-origin",
      headers: mutationHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        state,
        sections,
        annotated: options.annotated === true,
      }),
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ProposalError("Could not reach the server.");
  }

  if (!response.ok) {
    const data: unknown = await response.json().catch(() => null);
    throw new ProposalError(
      isRecord(data) && typeof data.error === "string"
        ? data.error
        : `The export failed with status ${String(response.status)}.`,
    );
  }

  return {
    blob: await response.blob(),
    filename:
      filenameFrom(response.headers.get("Content-Disposition")) ??
      "proposal.docx",
  };
}

/** The server names the file after the client. Falls back rather than throws. */
function filenameFrom(header: string | null): string | null {
  if (!header) return null;
  const match = /filename="([^"]+)"/.exec(header);
  return match?.[1] ?? null;
}

/* ------------------------------------------------------------ stored shape */

export interface StoredProposal {
  readonly state: ProposalState;
  /** What was said, so the conversation survives a reload. */
  readonly transcript: readonly TranscriptEntry[];
}

export interface TranscriptEntry {
  readonly id: string;
  readonly author: "user" | "vault";
  readonly text: string;
  /** Set on a Vault turn: the questions it asked, rendered as a list. */
  readonly questions?: readonly ProposalQuestion[];
  /** Set on a Vault turn: what that turn learned, shown as confirmable. */
  readonly learned?: readonly ProposalFact[];
  /** Set when this row is the generated document. */
  readonly sections?: readonly ProposalSection[];
  /** Set when this row is a draft Vault produced. Stored here rather than
   *  beside the transcript so it survives a reload with the row that shows
   *  it: a persisted row pointing at in-memory state renders as blank. */
  readonly draft?: DraftOutcome;
}

/**
 * Read a saved proposal back from whatever it was written to.
 *
 * Parsing only. Where proposals are kept is `lib/proposals/repository.ts` and
 * nowhere else; this file knows the shape and not the storage, which is what
 * lets the same parser serve localStorage today and an endpoint later.
 *
 * Defensive throughout: storage is shared with older and newer builds, so a
 * record whose shape has drifted comes back null rather than crashing the page
 * that opens it, and unknown extra fields are ignored.
 */
export function parseStoredProposal(value: unknown): StoredProposal | null {
  if (!isRecord(value)) return null;

  const state = parseState(value.state);
  if (!state) return null;

  return {
    state,
    transcript: arr(value.transcript)
      .map((entry): TranscriptEntry | null =>
        isRecord(entry) &&
        typeof entry.id === "string" &&
        typeof entry.text === "string"
          ? {
              id: entry.id,
              author: entry.author === "user" ? "user" : "vault",
              text: entry.text,
              questions: parseQuestions(entry.questions),
              learned: parseFacts(entry.learned),
              ...(isRecord(entry.draft)
                ? { draft: parseDraft(entry.draft) }
                : {}),
              ...(Array.isArray(entry.sections)
                ? {
                    sections: entry.sections
                      .map(parseSection)
                      .filter((s): s is ProposalSection => s !== null),
                  }
                : {}),
            }
          : null,
      )
      .filter((entry): entry is TranscriptEntry => entry !== null),
  };
}

/* -------------------------------------------------------------------- helpers */

function arr(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function num(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function strings(value: unknown): string[] {
  return arr(value).filter((item): item is string => typeof item === "string");
}
