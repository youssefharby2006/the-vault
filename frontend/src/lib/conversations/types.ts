/**
 * The Vault | Conversation model
 * -----------------------------------------------------------------------------
 * Plain data. No React, no storage, no transport.
 *
 * `role` is spelled `author` and carries "user" | "assistant" because that is
 * the shape ChatMessage already renders. Renaming it would have meant editing a
 * component that works, for no visible gain, so the model matches the view
 * rather than the other way round. The existing MockMessage / MockSource names
 * are kept as aliases of these types, so every existing import still resolves.
 */

export interface ConversationSource {
  readonly marker: number;
  readonly title: string;
  /** Present on graph-generated sources. Optional for stored legacy messages. */
  readonly source?: "internal" | "external";
  readonly source_pipeline?: "notion" | "clickup";
  readonly url?: string | null;
  /** Retained so conversations saved by earlier builds remain readable. */
  readonly section?: string;
}

/**
 * A file that was sent with a question.
 *
 * Name and size only. The parsed text is deliberately not kept here: a PDF
 * runs to megabytes, localStorage holds about five, and one large upload
 * would blow the quota and take the entire conversation history with it.
 * This is a label saying what went with the message, not a copy of it.
 */
export interface MessageAttachment {
  readonly name: string;
  /** Bytes of the original file, for display. */
  readonly size: number;
}

/** How serious a finding is, worst first. */
export const SEVERITY_ORDER = [
  "critical",
  "high",
  "medium",
  "low",
  "info",
] as const;

export type ReviewSeverity = (typeof SEVERITY_ORDER)[number];

/** What a task is worth doing before. The severities minus "info". */
export const PRIORITY_ORDER = ["critical", "high", "medium", "low"] as const;

export type ActionPriority = (typeof PRIORITY_ORDER)[number];

/**
 * How ready the documents are to be sent, worst first.
 *
 * The backend clamps this against the severity counts before it arrives, so a
 * verdict can never read better than the findings underneath it. The view can
 * therefore show it as stated.
 */
export const READINESS_ORDER = [
  "blocked",
  "not_ready",
  "needs_edits",
  "ready",
] as const;

export type Readiness = (typeof READINESS_ORDER)[number];

/** Where a finding was grounded, for the reader who wants to check. */
export interface ReviewEvidence {
  readonly source: string;
  readonly title: string;
  readonly url: string | null;
}

/**
 * One thing the reviewer found wrong, and where.
 *
 * `id` is the backend's `finding_id`, not a position in an array. Action items
 * reference findings by it, so it has to survive the trip from the payload
 * intact or the checklist loses its links.
 *
 * `locators` is resolved on arrival rather than stored as raw segment ids.
 * The backend reports `doc_9f2a:14`, which is correct and unreadable; the
 * human location for that id lives in the analyses, so the API layer joins the
 * two and the view receives "p. 3" without having to know how.
 */
export interface ReviewFinding {
  readonly id: string;
  readonly category: string;
  readonly severity: ReviewSeverity;
  readonly status: string;
  readonly summary: string;
  readonly recommendation: string | null;
  readonly locators: readonly string[];
  readonly evidence: readonly ReviewEvidence[];
  /** Absent on cross-document findings, which belong to no single file. */
  readonly documentName?: string;
}

/**
 * One task on the checklist, standing for the findings that demand it.
 *
 * The unit the review is meant to be used in. `findingIds` are validated
 * server-side against findings that exist, so every one of them resolves.
 */
export interface ReviewActionItem {
  readonly id: string;
  readonly title: string;
  readonly priority: ActionPriority;
  readonly whyItMatters: string;
  readonly whatToChange: string;
  readonly findingIds: readonly string[];
  /** Human document names, resolved on arrival from the document ids. */
  readonly documentNames: readonly string[];
}

export interface ReviewOpenQuestion {
  readonly question: string;
  readonly why: string;
  readonly locator: string | null;
}

export interface ReviewFileProblem {
  readonly name: string;
  readonly stage: string;
  readonly error: string;
}

/** One reviewed file, with what was found in it. */
export interface ReviewDocumentSummary {
  readonly id: string;
  readonly name: string;
  readonly fileType: string;
  readonly findingCount: number;
  readonly worstSeverity: ReviewSeverity | null;
}

/**
 * A completed review, as the UI needs it.
 *
 * Flattened from the API payload on arrival so the view does no joining and no
 * lookups. Findings already carry their document name and their locations, and
 * action items already carry their document names.
 */
export interface ReviewResult {
  readonly documentNames: readonly string[];
  readonly documents: readonly ReviewDocumentSummary[];
  /**
   * How many documents were actually analysed and reviewed.
   *
   * Distinct from documentNames.length, which counts what arrived. A file
   * can parse and still fail later, and reporting "no issues found" for a
   * document nobody read is the worst thing this view could say.
   */
  readonly reviewedCount: number;
  /** Three to five sentences for someone who will read nothing else. */
  readonly executiveSummary: string;
  readonly readiness: Readiness | null;
  readonly readinessRationale: string;
  /**
   * "model" when a model wrote the summary and grouped the checklist,
   * "derived" when its output could not be validated and the checklist was
   * assembled mechanically from the findings. Shown, not hidden: a reader
   * deciding whether to trust a verdict should know which one this is.
   */
  readonly synthesisSource: "model" | "derived" | null;
  readonly actionItems: readonly ReviewActionItem[];
  readonly documentFindings: readonly ReviewFinding[];
  readonly crossFindings: readonly ReviewFinding[];
  readonly openQuestions: readonly ReviewOpenQuestion[];
  readonly problems: readonly ReviewFileProblem[];
  /** The written review. Shown under the structure, not instead of it. */
  readonly narrative: string;
  readonly latencyMs: number;
}

export interface ConversationMessage {
  readonly id: string;
  readonly author: "user" | "assistant";
  /** Markdown. Inline [n] markers resolve to sources. */
  readonly body: string;
  readonly sources?: readonly ConversationSource[];
  /** Present when the question was sent with a document attached. */
  readonly attachment?: MessageAttachment;
  /**
   * Set when the turn did not finish: the model broke, or the person navigated
   * away mid-answer. The body is whatever was delivered before that.
   *
   * Present so a truncated answer is never redisplayed as a complete one. An
   * answer that stops halfway through a caveat is the exact failure this
   * product cannot afford.
   */
  readonly error?: string;
  /** Present when this message is the result of /review. */
  readonly review?: ReviewResult;
}

/**
 * A row in Previous chats. No messages.
 *
 * Separate from `Conversation` because the sidebar lists every conversation and
 * the transcript is only ever needed for the open one. Loading thirty
 * transcripts to render thirty titles is the shape this type exists to prevent.
 */
export interface ConversationSummary {
  readonly id: string;
  readonly title: string;
  /** ISO string. Sort key for Previous chats: most recently active first. */
  readonly updatedAt: string;
  readonly messageCount: number;
}

export interface Conversation extends ConversationSummary {
  readonly messages: readonly ConversationMessage[];
}

/** Most recently active first. */
export function byRecentActivity(
  a: ConversationSummary,
  b: ConversationSummary,
): number {
  return b.updatedAt.localeCompare(a.updatedAt);
}

/**
 * Derives a list title from the first user message, the way ChatGPT does.
 *
 *   1. collapse whitespace, so a pasted multi-line question does not produce a
 *      title with newlines in it
 *   2. prefer the first sentence when it fits, since a question's first
 *      sentence is almost always the actual subject
 *   3. otherwise cut on a word boundary and add an ellipsis, never mid-word
 *   4. drop trailing punctuation, because a column of titles ending in question
 *      marks reads noisier than it is
 *   5. never return empty
 */
export function titleFromMessage(body: string): string {
  const flat = body.replace(/\s+/g, " ").trim();
  if (!flat) return "New conversation";

  const limit = 46;
  const firstSentence = flat.split(/(?<=[.!?])\s/)[0] ?? flat;
  const candidate =
    firstSentence.length > 0 && firstSentence.length <= limit
      ? firstSentence
      : truncateOnWord(flat, limit);

  const cleaned = stripTrailingPunctuation(candidate);
  if (!cleaned) return "New conversation";
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

function truncateOnWord(value: string, limit: number): string {
  if (value.length <= limit) return value;
  const head = value.slice(0, limit);
  const lastSpace = head.lastIndexOf(" ");
  // A single word longer than the limit has no boundary to cut on, so a hard
  // cut is the only option left.
  const cut = lastSpace > limit * 0.5 ? head.slice(0, lastSpace) : head;
  return `${stripTrailingPunctuation(cut)}…`;
}

function stripTrailingPunctuation(value: string): string {
  return value.replace(/[\s.,;:!?\-–—]+$/u, "");
}

/**
 * A temporary id, for a message or conversation that exists only in this tab.
 *
 * Real ids come from the server. These are placeholders for the window between
 * pressing send and the server answering, and every one of them is replaced by
 * the server's id when it does. Prefixed so a local id is recognisable in a
 * debugger, and unique enough for one browser, which is all it has to be.
 */
export function newId(prefix: string): string {
  return `${prefix}_${Date.now().toString(36)}_${Math.random()
    .toString(36)
    .slice(2, 8)}`;
}
