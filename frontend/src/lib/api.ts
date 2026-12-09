import { mutationHeaders } from "@/lib/auth";
import type { ConversationSource } from "@/lib/conversations";

// Exported so the review client can reuse the transport rather than keep a
// second copy of the SSE framing. The two endpoints stream the same way; only
// what they stream differs.
export const API_BASE = "/api";

/**
 * Thrown when the server says nobody is signed in.
 *
 * Its own class because the caller's response is different in kind: not "try
 * again" but "your session ended, sign in". The route guard picks this up on
 * the next render once the auth provider refreshes.
 */
export class NotAuthenticatedError extends Error {
  constructor() {
    super("Your session has ended. Sign in again to continue.");
    this.name = "NotAuthenticatedError";
  }
}

export interface AskDone {
  answer: string;
  latencyMs: {
    total: number;
  };
}

export interface AskCallbacks {
  onStage: (stage: string, message: string) => void;
  onToken: (text: string) => void;
  onSources: (sources: ConversationSource[]) => void;
  /**
   * Where the server filed this turn.
   *
   * Arrives first, before any token, and arrives even when the answer then
   * fails: the question is stored before the graph runs, so a conversation
   * exists either way. `created` distinguishes a new thread from a reply in an
   * existing one.
   */
  onConversation: (conversationId: string, created: boolean) => void;
  /**
   * The name the server gave a new conversation, made from the planner's
   * contextualized reading of its first question. Arrives only for a new
   * conversation whose question went through the planner.
   */
  onTitle?: (conversationId: string, title: string) => void;
  onDone: (result: AskDone) => void;
  onError: (message: string, code?: string) => void;
}

/** What a question needs beyond its text. */
export interface AskOptions {
  /** Omitted to start a new conversation, which the server then creates. */
  conversationId?: string;
  /**
   * Title for a conversation being created, shown the moment it is sent.
   *
   * The server stores it, then replaces it with one made from the planner's
   * contextualized question once that exists and says so with a `title`
   * event. A local command skips the planner and keeps this one.
   */
  title?: string;
  document?: UploadedDocument;
}

/**
 * A file the server has already parsed, as returned by `uploadDocument`.
 *
 * The client holds it and sends it back with every question it should apply
 * to. The server keeps no copy between requests, so an attachment survives a
 * backend restart, and nothing about it is ever written to the index.
 */
export interface UploadedDocument {
  readonly name: string;
  readonly fileType: string;
  readonly content: string;
  readonly metadata: Record<string, unknown>;
  /** Size of the original file in bytes, for display only. */
  readonly size: number;
}

export async function askQuestion(
  question: string,
  callbacks: AskCallbacks,
  signal?: AbortSignal,
  options: AskOptions = {},
): Promise<void> {
  const { conversationId, title, document } = options;

  const response = await fetch(`${API_BASE}/ask`, {
    method: "POST",
    // The CSRF token the session issued. Without it the server refuses every
    // state-changing request, /ask included.
    headers: mutationHeaders({ "Content-Type": "application/json" }),
    credentials: "same-origin",
    body: JSON.stringify({
      question,
      ...(conversationId ? { conversation_id: conversationId } : {}),
      ...(title ? { title } : {}),
      ...(document
        ? {
            document: {
              name: document.name,
              file_type: document.fileType,
              content: document.content,
              metadata: document.metadata,
            },
          }
        : {}),
    }),
    signal,
  });

  if (response.status === 401) {
    callbacks.onError(new NotAuthenticatedError().message, "not_authenticated");
    return;
  }

  if (!response.ok || !response.body) {
    callbacks.onError(`Request failed with status ${String(response.status)}.`);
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

      const shouldStop = dispatchEvent(event, callbacks);
      if (shouldStop) {
        await reader.cancel();
        return;
      }
    }

    if (done) break;
  }

  if (buffer.trim()) {
    const event = parseSseEvent(buffer);
    if (event && dispatchEvent(event, callbacks)) return;
  }

  callbacks.onError("The response stream ended before completion.");
}

export interface ParsedSseEvent {
  event: string;
  data: unknown;
}

export function parseSseEvent(block: string): ParsedSseEvent | null {
  let event = "";
  const dataLines: string[] = [];

  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith("event:")) {
      event = line.slice(6).trimStart();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }

  if (!event || dataLines.length === 0) return null;

  try {
    return {
      event,
      data: JSON.parse(dataLines.join("\n")),
    };
  } catch {
    return {
      event: "error",
      data: {
        message: "The server returned an invalid streaming response.",
        code: "invalid_stream",
      },
    };
  }
}

function dispatchEvent(event: ParsedSseEvent, callbacks: AskCallbacks): boolean {
  if (!isRecord(event.data)) return false;

  switch (event.event) {
    case "stage": {
      const { stage, message } = event.data;
      if (typeof stage === "string" && typeof message === "string") {
        callbacks.onStage(stage, message);
      }
      return false;
    }

    case "conversation": {
      const id = event.data.conversation_id;
      if (typeof id === "string" && id) {
        callbacks.onConversation(id, event.data.created === true);
      }
      return false;
    }

    case "title": {
      const { conversation_id: id, title } = event.data;
      if (typeof id === "string" && id && typeof title === "string" && title) {
        callbacks.onTitle?.(id, title);
      }
      return false;
    }

    case "sources": {
      const rawSources = event.data.sources;
      if (Array.isArray(rawSources)) {
        callbacks.onSources(
          rawSources
            .map(parseSource)
            .filter((source): source is ConversationSource => source !== null),
        );
      }
      return false;
    }

    case "token": {
      const { text } = event.data;
      if (typeof text === "string") callbacks.onToken(text);
      return false;
    }

    case "done": {
      const answer = event.data.answer;
      const latency = event.data.latency_ms;
      callbacks.onDone({
        answer: typeof answer === "string" ? answer : "",
        latencyMs: {
          total:
            isRecord(latency) && typeof latency.total === "number"
              ? latency.total
              : 0,
        },
      });
      return true;
    }

    case "error": {
      const message = event.data.message;
      const code = event.data.code;
      callbacks.onError(
        typeof message === "string" ? message : "Unable to complete the request.",
        typeof code === "string" ? code : undefined,
      );
      return true;
    }

    default:
      return false;
  }
}

function parseSource(value: unknown): ConversationSource | null {
  if (!isRecord(value)) return null;

  const { id, title, source, url, source_pipeline } = value;
  if (typeof id !== "number" || typeof title !== "string") return null;
  if (source !== "internal" && source !== "external") return null;
  if (url !== null && typeof url !== "string") return null;

  return {
    marker: id,
    title,
    source,
    url,
    ...(source_pipeline === "notion" || source_pipeline === "clickup"
      ? { source_pipeline }
      : {}),
  };
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/** Thrown when the server refuses or cannot read a file. Message is displayable. */
export class UploadError extends Error {}

/**
 * Sends a file to `/api/upload` and returns what the server managed to parse.
 *
 * The server is the authority on whether a file is usable: the browser-side
 * check is a courtesy that catches the obvious cases early, but only the
 * parser knows that a PDF is a scan with no text layer in it.
 */
export async function uploadDocument(
  file: File,
  signal?: AbortSignal,
): Promise<UploadedDocument> {
  const form = new FormData();
  form.append("file", file);

  let response: Response;
  try {
    response = await fetch(`${API_BASE}/upload`, {
      method: "POST",
      // No Content-Type: the browser sets the multipart boundary itself, and
      // naming it here would produce a body the server cannot parse.
      headers: mutationHeaders(),
      credentials: "same-origin",
      body: form,
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new UploadError("Could not reach the server.");
  }

  if (response.status === 401) throw new NotAuthenticatedError();

  const data: unknown = await response.json().catch(() => null);

  if (!response.ok) {
    const message =
      isRecord(data) && typeof data.error === "string"
        ? data.error
        : `Upload failed with status ${String(response.status)}.`;
    throw new UploadError(message);
  }

  if (
    !isRecord(data) ||
    typeof data.name !== "string" ||
    typeof data.file_type !== "string" ||
    typeof data.content !== "string"
  ) {
    throw new UploadError("The server returned an unreadable upload response.");
  }

  return {
    name: data.name,
    fileType: data.file_type,
    content: data.content,
    metadata: isRecord(data.metadata) ? data.metadata : {},
    size: typeof data.size === "number" ? data.size : file.size,
  };
}

export interface HealthStatus {
  status: string;
  ollama: boolean;
  retriever_loaded: boolean;
  graph_ready: boolean;
  startup_error: string | null;
}

export async function checkHealth(): Promise<HealthStatus> {
  const response = await fetch(`${API_BASE}/health`);
  const data: unknown = await response.json();

  if (!isRecord(data)) {
    throw new Error("The server returned an invalid health response.");
  }

  return {
    status: typeof data.status === "string" ? data.status : "degraded",
    ollama: data.ollama === true,
    retriever_loaded: data.retriever_loaded === true,
    graph_ready: data.graph_ready === true,
    startup_error:
      typeof data.startup_error === "string" ? data.startup_error : null,
  };
}
