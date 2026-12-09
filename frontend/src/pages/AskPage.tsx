import * as React from "react";

import { useNavigate, useSearchParams } from "react-router-dom";
import { AlertTriangle, Trash2 } from "lucide-react";

import { ThinkingIndicator } from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  useConversation,
  useDocumentTitle,
  usePrefersReducedMotion,
} from "@/hooks";
import {
  adoptConversation,
  appendMessage,
  applyServerTitle,
  beginConversation,
  deleteConversation,
  DRAFT_PATH,
  loadTranscript,
  newId,
  titleFromMessage,
  type ConversationMessage,
  type ConversationSource,
} from "@/lib/conversations";
import { askQuestion, type UploadedDocument } from "@/lib/api";
import { reviewDocuments } from "@/lib/review-api";

import { ChatEmptyState } from "@/components/chat/ChatEmptyState";
import { ChatMessage } from "@/components/chat/ChatMessage";
import {
  MessageComposer,
  type ComposerSubmission,
} from "@/components/chat/MessageComposer";
import { ReviewProgress } from "@/components/chat/ReviewProgress";

const PROPOSAL_PATH = "/build-proposal";

const DEFAULT_STAGE = "Working on your question";

/**
 * How long a stop waits before re-reading the transcript. The server stores
 * whatever was delivered when the connection drops, and it needs a moment to
 * notice the disconnect and write it.
 */
const STOP_REREAD_MS = 1500;

interface ActiveRequest {
  controller: AbortController;
  /** Reassigned when the server reports the real conversation id. */
  conversationId: string;
  assistantId: string;
  /** A review is not stored by the server, so a stop cannot re-read it. */
  kind: "ask" | "review";
}

/** A review's named stages, shown while it runs over minutes. */
interface ReviewState {
  history: string[];
  current: string;
  chars: number;
}

export function AskPage() {
  useDocumentTitle("Ask a question");

  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const activeId = searchParams.get("c");
  const conversation = useConversation(activeId);
  const messages = conversation?.messages ?? [];

  const [pendingFor, setPendingFor] = React.useState<string | null>(null);
  const pending = pendingFor !== null && pendingFor === activeId;

  const [streamingMessage, setStreamingMessage] =
    React.useState<ConversationMessage | null>(null);
  const [stageMessage, setStageMessage] = React.useState(DEFAULT_STAGE);
  const [review, setReview] = React.useState<ReviewState | null>(null);
  /**
   * Why the last turn did not complete.
   *
   * Deliberately not a message. A failure is something that happened to the
   * request, not something the assistant said, and storing it as a turn would
   * put words in the system's mouth and then lose them on reload. It clears
   * when the next question is sent.
   */
  const [failure, setFailure] = React.useState<string | null>(null);

  const prefersReducedMotion = usePrefersReducedMotion();
  const scrollRef = React.useRef<HTMLDivElement | null>(null);
  const activeRequestRef = React.useRef<ActiveRequest | null>(null);

  React.useEffect(() => {
    return () => {
      activeRequestRef.current?.controller.abort();
    };
  }, []);

  React.useEffect(() => {
    const activeRequest = activeRequestRef.current;
    if (!activeRequest || activeRequest.conversationId === activeId) return;

    activeRequest.controller.abort();
    activeRequestRef.current = null;
    setPendingFor(null);
    setStreamingMessage(null);
    setReview(null);
    setStageMessage(DEFAULT_STAGE);
  }, [activeId]);

  React.useEffect(() => {
    const node = scrollRef.current;
    if (!node) return;
    node.scrollTo({
      top: node.scrollHeight,
      behavior: prefersReducedMotion ? "auto" : "smooth",
    });
  }, [
    activeId,
    messages.length,
    pending,
    streamingMessage?.body,
    stageMessage,
    review?.history.length,
    prefersReducedMotion,
  ]);

  /**
   * Re-read the transcript from the server after a turn that did not finish.
   *
   * The database is the record. On a failure the server may have stored a
   * partial answer marked incomplete, or nothing at all, and re-reading is the
   * only way for the screen to show which without guessing.
   */
  function finishFromServer(conversationId: string) {
    if (conversationId.startsWith("local_")) return;
    void loadTranscript(conversationId, { force: true });
  }

  function clearRequest() {
    activeRequestRef.current = null;
    setPendingFor(null);
    setStreamingMessage(null);
    setReview(null);
    setStageMessage(DEFAULT_STAGE);
  }

  /**
   * End the request in progress.
   *
   * Nothing is written from here. For a question the server keeps what was
   * delivered, marked incomplete, and the transcript is re-read to show
   * exactly that, so the screen and a later reload agree. A review is not
   * stored by the server, so a stop leaves a notice and no message.
   */
  function stop() {
    const request = activeRequestRef.current;
    if (!request) return;
    request.controller.abort();
    const { conversationId, kind } = request;
    clearRequest();
    if (kind === "review") {
      setFailure("Stopped before the review finished.");
      return;
    }
    window.setTimeout(() => {
      finishFromServer(conversationId);
    }, STOP_REREAD_MS);
  }

  /** Put the person's message on screen, in this conversation or a new one. */
  function place(userMessage: ConversationMessage): {
    targetId: string;
    isNewConversation: boolean;
  } {
    // The conversation goes on screen before the server has heard of it. The
    // id here is local and temporary; /api/ask creates the real one and
    // reports it back, at which point the two are reconciled.
    if (activeId === null) {
      const started = beginConversation(userMessage);
      setSearchParams({ c: started.id }, { replace: true });
      return { targetId: started.id, isNewConversation: true };
    }
    appendMessage(activeId, userMessage);
    return { targetId: activeId, isNewConversation: false };
  }

  function send(submission: ComposerSubmission) {
    // One request at a time, because every question is a paid run. The
    // composer is disabled while busy, but that prop only arrives on the next
    // render; this ref is set synchronously, so nothing can start a second
    // run in between. Switching conversation clears it (see the effect above).
    if (activeRequestRef.current) return;
    if (submission.mode === "proposal") {
      // A jump rather than a message. The builder is a page with a checklist
      // beside the conversation and a draft that outlives one exchange, so it
      // does not fit inside a chat turn.
      void navigate(PROPOSAL_PATH);
      return;
    }

    if (submission.mode === "review") {
      startReview(submission);
      return;
    }

    ask(submission.text, submission.document);
  }

  function ask(body: string, document?: UploadedDocument) {
    setFailure(null);
    // Name and size only. The parsed text stays in the composer's state for
    // the request; storing it per message would fill localStorage in a few
    // uploads and lose the history it was meant to preserve.
    const userMessage: ConversationMessage = {
      id: newId("msg"),
      author: "user",
      body,
      ...(document
        ? { attachment: { name: document.name, size: document.size } }
        : {}),
    };

    const placed = place(userMessage);
    // Reassigned from a callback below, when the server reports the real id.
    let targetId = placed.targetId;
    const isNewConversation = placed.isNewConversation;

    const controller = new AbortController();
    const assistantId = newId("msg");

    activeRequestRef.current = {
      controller,
      conversationId: targetId,
      assistantId,
      kind: "ask",
    };
    setPendingFor(targetId);
    setStreamingMessage({
      id: assistantId,
      author: "assistant",
      body: "",
    });
    setReview(null);
    setStageMessage(DEFAULT_STAGE);

    let bodyAcc = "";
    let sourcesAcc: ConversationSource[] = [];

    const isCurrentRequest = () =>
      activeRequestRef.current?.assistantId === assistantId;

    const clearCurrentRequest = () => {
      if (!isCurrentRequest()) return;
      clearRequest();
    };

    askQuestion(
      body,
      {
        onConversation(serverId) {
          if (!isCurrentRequest()) return;
          if (serverId === targetId) return;

          // The server created the conversation and gave it a real id. Swap the
          // local one everywhere it is held, before anything else notices the
          // mismatch:
          //
          //   the store       so the sidebar row points at a real conversation
          //   this closure    so the answer is appended to the right thread
          //   the request     so the "navigated away" effect below does not
          //                   read the URL change as the person leaving and
          //                   abort the answer they are waiting for
          //   the URL         so a reload lands on the conversation, not a draft
          const localId = targetId;
          adoptConversation(localId, serverId);
          targetId = serverId;

          const request = activeRequestRef.current;
          if (request) request.conversationId = serverId;

          setPendingFor(serverId);
          setSearchParams({ c: serverId }, { replace: true });
        },
        onTitle(serverId, title) {
          // Applied even when this request is no longer the one on screen:
          // the title is stored either way, and the sidebar should match it.
          applyServerTitle(serverId, title);
        },
        onStage(_stage, message) {
          if (!isCurrentRequest()) return;
          setStageMessage(message);
        },
        onToken(text) {
          if (!isCurrentRequest()) return;
          bodyAcc += text;
          setStreamingMessage((current) =>
            current?.id === assistantId ? { ...current, body: bodyAcc } : current,
          );
        },
        onSources(sources) {
          if (!isCurrentRequest()) return;
          sourcesAcc = sources;
          setStageMessage(sourceProgressMessage(sources));
          setStreamingMessage((current) =>
            current?.id === assistantId ? { ...current, sources } : current,
          );
        },
        onDone(result) {
          if (!isCurrentRequest()) return;

          const answer = result.answer || bodyAcc;
          // Only when there is something to show. The server stores no
          // assistant row for an empty answer, and inventing one here would
          // put a message on screen that disappears on the next reload.
          if (answer) {
            appendMessage(targetId, {
              id: assistantId,
              author: "assistant",
              body: answer,
              sources: sourcesAcc.length > 0 ? sourcesAcc : undefined,
            });
          } else {
            setFailure("The Vault returned no answer. Try asking again.");
          }
          clearCurrentRequest();
        },
        onError(message) {
          if (!isCurrentRequest()) return;
          // The reason goes in a notice, not into the message body. The server
          // stores exactly the text that was delivered, and a client that
          // appended an explanation to it would show one thing now and a
          // different thing after a reload.
          setFailure(message);
          finishFromServer(targetId);
          clearCurrentRequest();
        },
      },
      controller.signal,
      {
        // Omitted for a new thread, which is what tells the server to create
        // one. A local id would mean nothing to it.
        conversationId: isNewConversation ? undefined : targetId,
        // Only when creating. Shown at once; the server swaps in one made
        // from the planner's reading of the question when that exists
        // (onTitle above).
        ...(isNewConversation ? { title: titleFromMessage(body) } : {}),
        document,
      },
    ).catch((err: unknown) => {
      if (err instanceof DOMException && err.name === "AbortError") return;
      if (!isCurrentRequest()) return;

      setFailure("Connection lost. Please try again.");
      // The server may have written a partial answer before the connection
      // went, so what is on screen comes from the database rather than from a
      // guess about what happened.
      finishFromServer(targetId);
      clearCurrentRequest();
    });
  }

  /**
   * Run a review and show its progress until the structured result arrives.
   *
   * Unlike a question, the streamed text is not the answer here. It is
   * forwarded only as a liveness signal, and the result that lands in the
   * conversation is the structure carried by `onDone`.
   *
   * /review has no conversation on the server, so its turn is shown in this
   * browser only and is not there after a reload.
   */
  function startReview(submission: ComposerSubmission) {
    const files = [...(submission.files ?? [])];
    if (files.length === 0) return;
    setFailure(null);

    const label =
      submission.text ||
      `Review ${String(files.length)} ${files.length === 1 ? "document" : "documents"}`;

    const userMessage: ConversationMessage = {
      id: newId("msg"),
      author: "user",
      body: label,
      // One line naming the set. The files themselves are not stored: they go
      // to the server once and holding copies would fill memory.
      attachment: {
        name: files.map((file) => file.name).join(", "),
        size: files.reduce((total, file) => total + file.size, 0),
      },
    };

    const { targetId } = place(userMessage);

    const controller = new AbortController();
    const assistantId = newId("msg");

    activeRequestRef.current = {
      controller,
      conversationId: targetId,
      assistantId,
      kind: "review",
    };
    setPendingFor(targetId);
    setStreamingMessage(null);
    setReview({ history: [], current: "Preparing the documents", chars: 0 });

    const isCurrentRequest = () =>
      activeRequestRef.current?.assistantId === assistantId;

    const land = (message: ConversationMessage) => {
      if (!isCurrentRequest()) return;
      appendMessage(targetId, message);
      clearRequest();
    };

    reviewDocuments(
      files,
      {
        onStage(_stage, message) {
          if (!isCurrentRequest()) return;
          setReview((current) =>
            current === null
              ? current
              : {
                  // The stage that was running becomes the one just finished.
                  history: [...current.history, current.current],
                  current: message,
                  chars: current.chars,
                },
          );
        },
        onToken(text) {
          if (!isCurrentRequest()) return;
          // Counted, not shown. The written review is repeated inside the
          // result, and rendering it here only to replace it reads as a glitch.
          setReview((current) =>
            current === null
              ? current
              : { ...current, chars: current.chars + text.length },
          );
        },
        onDone(result) {
          land({
            id: assistantId,
            author: "assistant",
            body: "",
            review: result,
          });
        },
        onError(message) {
          if (!isCurrentRequest()) return;
          setFailure(`The review could not be completed. ${message}`);
          clearRequest();
        },
      },
      controller.signal,
    ).catch((err: unknown) => {
      if (err instanceof DOMException && err.name === "AbortError") return;
      if (!isCurrentRequest()) return;
      setFailure("Connection lost during the review. Please try again.");
      clearRequest();
    });
  }

  /** Delete the open chat on the server, then leave it for a fresh draft. */
  async function removeConversation(id: string) {
    const removed = await deleteConversation(id);
    if (removed) {
      void navigate(DRAFT_PATH, { replace: true });
    } else {
      setFailure("This chat could not be deleted. Try again.");
    }
  }

  const isEmpty = messages.length === 0 && !pending && !failure;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto">
        {isEmpty ? (
          <ChatEmptyState />
        ) : (
          <div className="mx-auto flex w-full max-w-composer flex-col gap-8 px-4 py-8 sm:px-6">
            {/* Only for a chat the server holds, and not mid-answer: a local id
                means the server has not filed it yet, and deleting under a
                running answer would leave the reply nowhere to land. */}
            {activeId && !activeId.startsWith("local") && !pending && messages.length > 0 ? (
              <div className="-mb-4 flex justify-end">
                <DeleteChat
                  onDelete={() => {
                    void removeConversation(activeId);
                  }}
                />
              </div>
            ) : null}

            {messages.map((message) => (
              <ChatMessage key={message.id} message={message} />
            ))}

            {pending && review ? (
              <div className="animate-fade-in pl-8 sm:pl-9">
                <ReviewProgress
                  history={review.history}
                  current={review.current}
                  streamedChars={review.chars}
                />
              </div>
            ) : pending ? (
              <div className="animate-fade-in pl-8 sm:pl-9">
                <ThinkingIndicator stage={stageMessage} />
              </div>
            ) : null}

            {pending && streamingMessage?.body ? (
              // Sources are passed even though the list is held back until the
              // answer finishes: the markers in the text resolve against them,
              // and blanking them here is what made a streaming `[1]` a bare
              // number with nothing behind it.
              <ChatMessage message={streamingMessage} streaming />
            ) : null}

            {/* Below the transcript, not in it. What is above this line is what
                the database holds; this is what happened to the request. */}
            {failure && !pending ? (
              <div
                role="alert"
                className="flex items-start gap-2.5 rounded-md border border-stop-border bg-stop-bg px-3 py-2.5 text-sm text-stop"
              >
                <AlertTriangle className="mt-px size-4 shrink-0" aria-hidden />
                <span>{failure}</span>
              </div>
            ) : null}
          </div>
        )}
      </div>

      <div className="shrink-0 px-4 pb-4 sm:px-6 sm:pb-6">
        <div className="mx-auto w-full max-w-composer">
          <MessageComposer onSend={send} busy={pending} onStop={stop} />
        </div>
      </div>
    </div>
  );
}

/**
 * Deleting the open chat, in two clicks: the same gesture as deleting a
 * proposal. The delete is real on the server and there is no undo, so the
 * pause between the clicks is what catches the wrong one. Moving the mouse
 * away cancels it.
 */
function DeleteChat({ onDelete }: { onDelete: () => void }) {
  const [confirming, setConfirming] = React.useState(false);

  if (!confirming) {
    return (
      <Button
        variant="ghost"
        size="sm"
        className="text-tertiary hover:text-primary"
        onClick={() => {
          setConfirming(true);
        }}
      >
        <Trash2 className="size-3.5" aria-hidden />
        Delete chat
      </Button>
    );
  }

  return (
    <div
      role="group"
      aria-label="Confirm deleting this chat"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-stop-border bg-stop-bg px-3 py-1.5"
      onMouseLeave={() => {
        setConfirming(false);
      }}
    >
      <span className="text-caption text-primary">
        Delete this chat and everything in it?
      </span>
      <button
        type="button"
        onClick={onDelete}
        className="text-caption font-medium text-stop underline-offset-2 hover:underline"
      >
        Delete
      </button>
      <button
        type="button"
        onClick={() => {
          setConfirming(false);
        }}
        className="text-caption text-tertiary underline-offset-2 hover:text-secondary hover:underline"
      >
        Keep it
      </button>
    </div>
  );
}

function sourceProgressMessage(sources: readonly ConversationSource[]): string {
  const internal = sources.filter(
    (source) => source.source === "internal",
  ).length;
  const external = sources.filter(
    (source) => source.source === "external",
  ).length;

  if (internal > 0 && external > 0) {
    return `Generating from ${String(internal)} internal and ${String(external)} external sources`;
  }
  if (internal > 0) return `Generating from ${String(internal)} internal sources`;
  if (external > 0) return `Generating from ${String(external)} external sources`;
  return "Generating answer without reviewed sources";
}
