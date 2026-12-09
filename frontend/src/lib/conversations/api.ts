/**
 * The Vault | Conversation transport
 * -----------------------------------------------------------------------------
 * Every call to /api/conversations, and the parsing of what comes back.
 *
 * Parsing is defensive in the same way the old localStorage reader was, and for
 * a related reason: a browser tab can be open across a deploy, so the server it
 * talks to at 5pm may not be the one it loaded from at 9am. A conversation whose
 * shape has drifted is dropped rather than allowed to crash the sidebar, and
 * unknown fields are ignored rather than fatal.
 *
 * Messages are deliberately not written from here. They are written by
 * /api/ask, because that is where the turn happens and where the server knows
 * the latency, the model and the evidence.
 */

import { mutationHeaders } from "@/lib/auth";

import type {
  Conversation,
  ConversationMessage,
  ConversationSource,
  ConversationSummary,
  MessageAttachment,
} from "./types";

const BASE = "/api/conversations";

/** A refusal the server explained. `notFound` is the one callers branch on. */
export class ConversationApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ConversationApiError";
    this.status = status;
  }

  get notFound(): boolean {
    return this.status === 404;
  }

  /** The session ended. The auth provider will notice on its next refresh. */
  get unauthenticated(): boolean {
    return this.status === 401;
  }
}

/** Narrower than RequestInit: headers here are always a plain record, which is
 *  what lets them be merged rather than replaced. */
interface ConversationRequestInit extends Omit<RequestInit, "headers"> {
  headers?: Record<string, string>;
}

async function request(
  path: string,
  init: ConversationRequestInit = {},
): Promise<unknown> {
  const method = init.method ?? "GET";

  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, {
      ...init,
      method,
      credentials: "same-origin",
      headers: {
        ...(init.body === undefined ? {} : { "Content-Type": "application/json" }),
        ...(method === "GET" ? {} : mutationHeaders()),
        ...init.headers,
      },
    });
  } catch {
    throw new ConversationApiError("Could not reach The Vault.", 0);
  }

  const payload: unknown = await response.json().catch(() => null);

  if (!response.ok) {
    const detail =
      isRecord(payload) && isRecord(payload.error) &&
      typeof payload.error.message === "string"
        ? payload.error.message
        : "That did not work.";
    throw new ConversationApiError(detail, response.status);
  }

  return payload;
}

/* ------------------------------------------------------------------- calls */

/** Every conversation for the signed-in person, most recently active first. */
export async function fetchConversations(): Promise<ConversationSummary[]> {
  const payload = await request("");
  if (!isRecord(payload) || !Array.isArray(payload.conversations)) return [];
  return payload.conversations
    .map(parseSummary)
    .filter((item): item is ConversationSummary => item !== null);
}

/** One conversation with its whole transcript. */
export async function fetchConversation(id: string): Promise<Conversation | null> {
  const payload = await request(`/${encodeURIComponent(id)}`);
  if (!isRecord(payload)) return null;
  return parseConversation(payload.conversation);
}

export async function deleteConversation(id: string): Promise<void> {
  await request(`/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** A conversation that matched a search, with the line of it that matched. */
export interface ConversationSearchHit {
  readonly id: string;
  readonly title: string;
  readonly updatedAt: string;
  /** A stretch of the first turn containing the query. Null when only the
   *  title matched. */
  readonly snippet: string | null;
}

/** The signed-in person's conversations whose title or messages contain
 *  `query`, most recently active first. */
export async function searchConversations(
  query: string,
  signal?: AbortSignal,
): Promise<ConversationSearchHit[]> {
  const payload = await request(`/search?q=${encodeURIComponent(query)}`, {
    signal,
  });
  if (!isRecord(payload) || !Array.isArray(payload.results)) return [];
  return payload.results
    .map(parseSearchHit)
    .filter((item): item is ConversationSearchHit => item !== null);
}

function parseSearchHit(value: unknown): ConversationSearchHit | null {
  const summary = parseSummary(value);
  if (!summary || !isRecord(value)) return null;
  const { snippet } = value;
  return {
    id: summary.id,
    title: summary.title,
    updatedAt: summary.updatedAt,
    snippet: typeof snippet === "string" && snippet ? snippet : null,
  };
}

/* ---------------------------------------------------------------- parsing */

function parseSummary(value: unknown): ConversationSummary | null {
  if (!isRecord(value)) return null;
  const { id, title, updatedAt, messageCount } = value;
  if (typeof id !== "string" || !id) return null;

  return {
    id,
    title: typeof title === "string" && title ? title : "New conversation",
    // A missing timestamp would sort unpredictably against real ones, so it
    // becomes the epoch and sinks to the bottom rather than floating to the top.
    updatedAt: typeof updatedAt === "string" ? updatedAt : new Date(0).toISOString(),
    messageCount: typeof messageCount === "number" ? messageCount : 0,
  };
}

function parseConversation(value: unknown): Conversation | null {
  const summary = parseSummary(value);
  if (!summary || !isRecord(value)) return null;

  const messages = Array.isArray(value.messages)
    ? value.messages
        .map(parseMessage)
        .filter((item): item is ConversationMessage => item !== null)
    : [];

  return { ...summary, messages };
}

function parseMessage(value: unknown): ConversationMessage | null {
  if (!isRecord(value)) return null;
  const { id, author, body, sources, attachment, error } = value;
  if (typeof id !== "string" || !id) return null;
  // The schema also permits 'system'. Nothing writes one, and the chat view has
  // no way to render one, so it is dropped rather than shown as a user turn.
  if (author !== "user" && author !== "assistant") return null;
  if (typeof body !== "string") return null;

  const parsedAttachment = parseAttachment(attachment);

  return {
    id,
    author,
    body,
    ...(parsedAttachment ? { attachment: parsedAttachment } : {}),
    ...(typeof error === "string" ? { error } : {}),
    ...(Array.isArray(sources)
      ? {
          sources: sources
            .map(parseSource)
            .filter((item): item is ConversationSource => item !== null),
        }
      : {}),
  };
}

function parseAttachment(value: unknown): MessageAttachment | null {
  if (!isRecord(value)) return null;
  const { name, size } = value;
  if (typeof name !== "string" || !name) return null;
  return { name, size: typeof size === "number" ? size : 0 };
}

function parseSource(value: unknown): ConversationSource | null {
  if (!isRecord(value)) return null;
  const { id, marker, title, source, url, section, source_pipeline } = value;

  // The server stores citations as the graph emitted them, where the marker is
  // called `id`. Both spellings are accepted so a stored answer and a live one
  // parse through the same function.
  const resolved =
    typeof marker === "number" ? marker : typeof id === "number" ? id : null;
  if (resolved === null) return null;
  if (typeof title !== "string") return null;

  if (source === "internal" || source === "external") {
    return {
      marker: resolved,
      title,
      source,
      url: typeof url === "string" ? url : null,
      ...(typeof section === "string" ? { section } : {}),
      ...(source_pipeline === "notion" || source_pipeline === "clickup"
        ? { source_pipeline }
        : {}),
    };
  }

  return typeof section === "string"
    ? { marker: resolved, title, section }
    : { marker: resolved, title };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}
