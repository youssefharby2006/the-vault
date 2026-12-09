/**
 * The Vault | Review client
 * -----------------------------------------------------------------------------
 * Talks to `/api/review` and flattens what comes back into the shape the view
 * renders.
 *
 * Separate from api.ts because the two endpoints answer different questions. A
 * question returns a paragraph with citations; a review returns a structure -
 * findings, severities, locations, open questions - and the streamed text is
 * the least important part of it.
 *
 * The transport is shared rather than copied: SSE framing comes from api.ts.
 */

import { mutationHeaders } from "@/lib/auth/api";
import {
  API_BASE,
  isRecord,
  parseSseEvent,
  type ParsedSseEvent,
} from "@/lib/api";
import {
  PRIORITY_ORDER,
  READINESS_ORDER,
  SEVERITY_ORDER,
  type ActionPriority,
  type Readiness,
  type ReviewActionItem,
  type ReviewDocumentSummary,
  type ReviewEvidence,
  type ReviewFileProblem,
  type ReviewFinding,
  type ReviewOpenQuestion,
  type ReviewResult,
  type ReviewSeverity,
} from "@/lib/conversations";

export interface ReviewCallbacks {
  /** Named stages, in order, so a run lasting minutes can show its progress. */
  onStage: (stage: string, message: string) => void;
  /** Fired as the written review streams. A liveness signal, not the answer. */
  onToken: (text: string) => void;
  onDone: (result: ReviewResult) => void;
  onError: (message: string, code?: string) => void;
}

/**
 * Sends files to be reviewed and reports progress until the result arrives.
 *
 * A review takes minutes and produces a structure, so the streamed tokens are
 * deliberately not treated as the answer: `onDone` carries it. They are
 * forwarded anyway because they are proof the run is still alive, which a
 * spinner cannot give you.
 */
export async function reviewDocuments(
  files: readonly File[],
  callbacks: ReviewCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const form = new FormData();
  for (const file of files) form.append("files", file);

  let response: Response;
  try {
    response = await fetch(`${API_BASE}/review`, {
      method: "POST",
      // The session cookie and its CSRF echo: every endpoint is signed-in only.
      credentials: "same-origin",
      headers: mutationHeaders(),
      body: form,
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    callbacks.onError("Could not reach the server.");
    return;
  }

  // A request that cannot be processed at all is refused before the stream
  // opens, so it arrives as JSON with a status code rather than as an SSE
  // error. Those messages are written to be shown.
  if (!response.ok || !response.body) {
    const data: unknown = await response.json().catch(() => null);
    callbacks.onError(
      isRecord(data) && typeof data.error === "string"
        ? data.error
        : `Review failed with status ${String(response.status)}.`,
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
      if (dispatch(event, callbacks)) {
        await reader.cancel();
        return;
      }
    }

    if (done) break;
  }

  if (buffer.trim()) {
    const event = parseSseEvent(buffer);
    if (event && dispatch(event, callbacks)) return;
  }

  callbacks.onError("The review ended before it finished.");
}

function dispatch(event: ParsedSseEvent, callbacks: ReviewCallbacks): boolean {
  if (!isRecord(event.data)) return false;

  switch (event.event) {
    case "stage": {
      const { stage, message } = event.data;
      if (typeof stage === "string" && typeof message === "string") {
        callbacks.onStage(stage, message);
      }
      return false;
    }

    case "token": {
      const { text } = event.data;
      if (typeof text === "string") callbacks.onToken(text);
      return false;
    }

    case "done": {
      callbacks.onDone(parseReviewPayload(event.data));
      return true;
    }

    case "error": {
      const { message, code } = event.data;
      callbacks.onError(
        typeof message === "string"
          ? message
          : "The review could not be completed.",
        typeof code === "string" ? code : undefined,
      );
      return true;
    }

    default:
      return false;
  }
}

/**
 * Flattens the API payload into what the view renders.
 *
 * Every join lives here on purpose, so the components do no lookups at all.
 * There are three:
 *
 *   segment_id  -> readable locator, recorded against the analyses
 *   finding_id  -> the finding itself, so an action item can carry its own
 *   document_id -> document name, so an action item can say which files
 *
 * An id that cannot be resolved degrades to nothing rather than to an internal
 * string on screen. That is deliberate: `doc_9f2a:14` in the interface is
 * worse than no location, because it looks like information.
 */
export function parseReviewPayload(data: Record<string, unknown>): ReviewResult {
  const locators = new Map<string, string>();

  for (const analysis of asArray(data.analyses)) {
    if (!isRecord(analysis)) continue;

    for (const key of ["items", "information_needs"] as const) {
      for (const entry of asArray(analysis[key])) {
        if (!isRecord(entry)) continue;
        const id = entry.segment_id;
        const locator = entry.locator;
        if (typeof id === "string" && typeof locator === "string") {
          locators.set(id, locator);
        }
      }
    }
  }

  const documentNamesById = new Map<string, string>();
  for (const entry of asArray(data.documents)) {
    if (!isRecord(entry)) continue;
    if (typeof entry.document_id === "string" && typeof entry.name === "string") {
      documentNamesById.set(entry.document_id, entry.name);
    }
  }

  const toFinding = (
    raw: unknown,
    fallbackId: string,
    documentName?: string,
  ): ReviewFinding | null => {
    if (!isRecord(raw)) return null;

    const summary = raw.summary;
    if (typeof summary !== "string" || !summary.trim()) return null;

    const recommendation = raw.recommendation;

    return {
      // The backend's id when it sent one. Action items reference it, so a
      // positional fallback would silently break every link.
      id: typeof raw.finding_id === "string" && raw.finding_id
        ? raw.finding_id
        : fallbackId,
      category: typeof raw.category === "string" ? raw.category : "finding",
      severity: isSeverity(raw.severity) ? raw.severity : "info",
      status: typeof raw.status === "string" ? raw.status : "issue",
      summary,
      recommendation:
        typeof recommendation === "string" && recommendation.trim()
          ? recommendation
          : null,
      locators: asArray(raw.segment_ids)
        .filter((id): id is string => typeof id === "string")
        .map((id) => locators.get(id))
        .filter((value): value is string => typeof value === "string"),
      evidence: asArray(raw.evidence)
        .map((entry): ReviewEvidence | null =>
          isRecord(entry) && typeof entry.title === "string"
            ? {
                source: typeof entry.source === "string" ? entry.source : "internal",
                title: entry.title,
                url: typeof entry.url === "string" ? entry.url : null,
              }
            : null,
        )
        .filter((entry): entry is ReviewEvidence => entry !== null),
      ...(documentName ? { documentName } : {}),
    };
  };

  const documentFindings: ReviewFinding[] = [];

  asArray(data.document_reviews).forEach((review, reviewIndex) => {
    if (!isRecord(review)) return;

    const name =
      typeof review.document_name === "string"
        ? review.document_name
        : "document";

    asArray(review.findings).forEach((raw, index) => {
      const parsed = toFinding(
        raw,
        `doc${String(reviewIndex)}_${String(index)}`,
        name,
      );
      if (parsed) documentFindings.push(parsed);
    });
  });

  const cross = isRecord(data.cross_document_review)
    ? data.cross_document_review
    : null;

  const crossFindings = asArray(cross?.findings)
    .map((raw, index) => toFinding(raw, `cross_${String(index)}`))
    .filter((value): value is ReviewFinding => value !== null);

  // Questions raised by comparing the documents that research could not
  // settle. Reported as still open, because that is what they are.
  const openQuestions = asArray(cross?.new_information_needs)
    .map((raw): ReviewOpenQuestion | null => {
      if (!isRecord(raw)) return null;
      const question = raw.question;
      if (typeof question !== "string" || !question.trim()) return null;

      return {
        question,
        why: typeof raw.why === "string" ? raw.why : "",
        locator: typeof raw.locator === "string" ? raw.locator : null,
      };
    })
    .filter((value): value is ReviewOpenQuestion => value !== null);

  const problems = asArray(data.failures)
    .map((raw): ReviewFileProblem | null => {
      if (!isRecord(raw)) return null;
      const name = raw.name;
      if (typeof name !== "string") return null;

      return {
        name,
        stage: typeof raw.stage === "string" ? raw.stage : "unknown",
        error:
          typeof raw.error === "string"
            ? raw.error
            : "This file could not be processed.",
      };
    })
    .filter((value): value is ReviewFileProblem => value !== null);

  const synthesis = isRecord(data.synthesis) ? data.synthesis : null;

  // A run that died before the final stage still has findings worth showing,
  // so an absent synthesis leaves the Overview thin rather than breaking it.
  const actionItems = asArray(synthesis?.action_items)
    .map((raw, index): ReviewActionItem | null => {
      if (!isRecord(raw)) return null;
      const title = raw.title;
      if (typeof title !== "string" || !title.trim()) return null;

      const findingIds = asArray(raw.finding_ids).filter(
        (id): id is string => typeof id === "string",
      );

      return {
        id:
          typeof raw.action_id === "string" && raw.action_id
            ? raw.action_id
            : `action_${String(index)}`,
        title,
        priority: isPriority(raw.priority) ? raw.priority : "medium",
        whyItMatters: typeof raw.why_it_matters === "string" ? raw.why_it_matters : "",
        whatToChange: typeof raw.what_to_change === "string" ? raw.what_to_change : "",
        findingIds,
        documentNames: asArray(raw.document_ids)
          .filter((id): id is string => typeof id === "string")
          .map((id) => documentNamesById.get(id))
          .filter((value): value is string => typeof value === "string"),
      };
    })
    .filter((value): value is ReviewActionItem => value !== null);

  const latency = isRecord(data.latency_ms) ? data.latency_ms.total : undefined;
  const counts = isRecord(data.counts) ? data.counts : null;
  const readinessValue: unknown = synthesis?.readiness;
  const sourceValue: unknown = synthesis?.source;

  return {
    documentNames: asArray(data.documents)
      .map((entry) =>
        isRecord(entry) && typeof entry.name === "string" ? entry.name : null,
      )
      .filter((value): value is string => value !== null),
    documents: documentSummaries(data, documentFindings),
    reviewedCount:
      typeof counts?.analysed === "number" ? counts.analysed : 0,
    executiveSummary:
      typeof synthesis?.executive_summary === "string"
        ? synthesis.executive_summary
        : "",
    readiness: isReadiness(readinessValue) ? readinessValue : null,
    readinessRationale:
      typeof synthesis?.readiness_rationale === "string"
        ? synthesis.readiness_rationale
        : "",
    synthesisSource:
      sourceValue === "model" || sourceValue === "derived" ? sourceValue : null,
    actionItems: sortByPriority(actionItems),
    documentFindings: sortBySeverity(documentFindings),
    crossFindings: sortBySeverity(crossFindings),
    openQuestions,
    problems,
    narrative: typeof data.final_review === "string" ? data.final_review : "",
    latencyMs: typeof latency === "number" ? latency : 0,
  };

  function documentSummaries(
    payload: Record<string, unknown>,
    perDocument: readonly ReviewFinding[],
  ): ReviewDocumentSummary[] {
    // Counted by name rather than by id, because that is the key the findings
    // already carry after the join above.
    const byName = new Map<string, ReviewFinding[]>();
    for (const finding of perDocument) {
      if (!finding.documentName) continue;
      const bucket = byName.get(finding.documentName) ?? [];
      bucket.push(finding);
      byName.set(finding.documentName, bucket);
    }

    return asArray(payload.documents)
      .map((entry): ReviewDocumentSummary | null => {
        if (!isRecord(entry)) return null;
        const name = entry.name;
        const id = entry.document_id;
        if (typeof name !== "string" || typeof id !== "string") return null;

        const found = byName.get(name) ?? [];
        const worst = found
          .map((finding) => finding.severity)
          .sort(
            (a, b) => SEVERITY_ORDER.indexOf(a) - SEVERITY_ORDER.indexOf(b),
          )[0];

        return {
          id,
          name,
          fileType: typeof entry.file_type === "string" ? entry.file_type : "",
          findingCount: found.length,
          worstSeverity: worst ?? null,
        };
      })
      .filter((value): value is ReviewDocumentSummary => value !== null);
  }
}

/** Worst first. A review is read from the top, so the top must matter most. */
function sortBySeverity(findings: ReviewFinding[]): ReviewFinding[] {
  return [...findings].sort(
    (a, b) =>
      SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity),
  );
}

/**
 * Blocking work first.
 *
 * The backend is asked to order these itself, and usually does. This is a
 * stable re-sort rather than a correction: a checklist whose second item is
 * critical and whose first is low reads as unordered, and the reader stops
 * trusting the order everywhere else.
 */
function sortByPriority(items: ReviewActionItem[]): ReviewActionItem[] {
  return [...items].sort(
    (a, b) =>
      PRIORITY_ORDER.indexOf(a.priority) - PRIORITY_ORDER.indexOf(b.priority),
  );
}

function isSeverity(value: unknown): value is ReviewSeverity {
  return (
    typeof value === "string" &&
    (SEVERITY_ORDER as readonly string[]).includes(value)
  );
}

function isPriority(value: unknown): value is ActionPriority {
  return (
    typeof value === "string" &&
    (PRIORITY_ORDER as readonly string[]).includes(value)
  );
}

function isReadiness(value: unknown): value is Readiness {
  return (
    typeof value === "string" &&
    (READINESS_ORDER as readonly string[]).includes(value)
  );
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}
