import * as React from "react";

import { FileText, MessageSquare, Search } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { useConversations, useHotkey, useProposals } from "@/hooks";
import {
  chatPath,
  searchConversations,
  type ConversationSearchHit,
} from "@/lib/conversations";
import { proposalPath } from "@/lib/proposals";
import { cn } from "@/lib/utils";

/**
 * The Vault | Search
 * -----------------------------------------------------------------------------
 * Finds a past chat or a saved proposal and opens it. Opened by the topbar's
 * Search button and by mod+K.
 *
 * Two sources, searched two ways, because they live in two places:
 *
 *   proposals  held in this browser, so they are filtered here, by title
 *   chats      held on the server, which searches titles and every turn; the
 *              titles already loaded answer at once while it works
 *
 * With nothing typed it lists recent work, because "the thing I had open
 * yesterday" is the commonest search there is. It finds things; it never asks
 * The Vault a question, so there is still one place to do that.
 */

const DEBOUNCE_MS = 200;
/** One letter matches everything and the server refuses it for that reason. */
const MIN_QUERY = 2;
const RECENT_CHATS = 8;
const RECENT_PROPOSALS = 3;

interface Result {
  readonly key: string;
  readonly kind: "proposal" | "chat";
  readonly title: string;
  /** The line of the chat that matched. Null when only the title did. */
  readonly snippet: string | null;
  readonly path: string;
}

interface ServerAnswer {
  /** The query it answers, so a slow answer never lands under a newer one. */
  readonly query: string;
  readonly hits: readonly ConversationSearchHit[];
}

export function SearchPalette({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const conversations = useConversations();
  const proposals = useProposals();

  const [query, setQuery] = React.useState("");
  const [answer, setAnswer] = React.useState<ServerAnswer | null>(null);
  const [failedFor, setFailedFor] = React.useState<string | null>(null);
  const [activeIndex, setActiveIndex] = React.useState(0);

  useHotkey("escape", onClose, { enableInFormFields: true });

  const trimmed = query.trim();
  const searching = trimmed.length >= MIN_QUERY;

  React.useEffect(() => {
    if (trimmed.length < MIN_QUERY) return;

    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      searchConversations(trimmed, controller.signal)
        .then((hits) => {
          setAnswer({ query: trimmed, hits });
        })
        .catch(() => {
          if (!controller.signal.aborted) setFailedFor(trimmed);
        });
    }, DEBOUNCE_MS);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [trimmed]);

  const answered = searching && answer?.query === trimmed;
  const failed = searching && failedFor === trimmed;
  const waiting = searching && !answered && !failed;

  const results = React.useMemo<Result[]>(() => {
    const needle = trimmed.toLowerCase();

    const proposalResults = (
      searching
        ? proposals.filter((item) => item.title.toLowerCase().includes(needle))
        : proposals.slice(0, RECENT_PROPOSALS)
    ).map(
      (item): Result => ({
        key: `p:${item.id}`,
        kind: "proposal",
        title: item.title,
        snippet: null,
        path: proposalPath(item.id),
      }),
    );

    const chatResults: Result[] =
      searching && answer?.query === trimmed
        ? answer.hits.map((hit) => ({
            key: `c:${hit.id}`,
            kind: "chat",
            title: hit.title,
            snippet: hit.snippet,
            path: chatPath(hit.id),
          }))
        : (searching
            ? conversations.filter((chat) =>
                chat.title.toLowerCase().includes(needle),
              )
            : conversations.slice(0, RECENT_CHATS)
          ).map((chat) => ({
            key: `c:${chat.id}`,
            kind: "chat",
            title: chat.title,
            snippet: null,
            path: chatPath(chat.id),
          }));

    return [...proposalResults, ...chatResults];
  }, [trimmed, searching, proposals, conversations, answer]);

  const active = Math.min(activeIndex, Math.max(results.length - 1, 0));

  function open(result: Result) {
    void navigate(result.path);
    onClose();
  }

  function handleKeyDown(event: React.KeyboardEvent<HTMLInputElement>) {
    if (results.length === 0) return;

    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveIndex((active + 1) % results.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveIndex((active - 1 + results.length) % results.length);
    } else if (event.key === "Enter" && !event.nativeEvent.isComposing) {
      const chosen = results[active];
      if (chosen) {
        event.preventDefault();
        open(chosen);
      }
    }
  }

  const empty = !searching
    ? "No chats or proposals yet."
    : waiting
      ? "Searching your chats"
      : `Nothing matches "${trimmed}".`;

  const footer = !searching
    ? "Recent work. Type to search titles and everything said in your chats."
    : waiting
      ? "Searching inside your chats"
      : failed
        ? "Could not search inside your chats, so only titles are matched."
        : "Titles and messages searched. Enter to open.";

  return (
    <div
      role="presentation"
      className="fixed inset-0 z-[60] grid animate-fade-in place-items-start justify-center bg-black/40 pt-[12vh] backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Search chats and proposals"
        onClick={(event) => {
          event.stopPropagation();
        }}
        className="flex max-h-[70vh] w-[min(600px,92vw)] animate-rise flex-col overflow-hidden rounded-xl border border-border bg-surface-overlay shadow-overlay"
      >
        <div className="hairline-b flex items-center gap-2.5 px-4 py-3">
          <Search className="size-4 shrink-0 text-tertiary" aria-hidden />
          <input
            autoFocus
            type="search"
            role="combobox"
            aria-expanded={results.length > 0}
            aria-controls="search-results"
            aria-activedescendant={
              results.length > 0 ? `search-result-${String(active)}` : undefined
            }
            aria-autocomplete="list"
            aria-label="Search chats and proposals"
            value={query}
            maxLength={200}
            onChange={(event) => {
              setQuery(event.target.value);
              setActiveIndex(0);
            }}
            onKeyDown={handleKeyDown}
            placeholder="Search your chats and proposals"
            className="min-w-0 flex-1 bg-transparent text-sm text-primary outline-none placeholder:text-tertiary"
          />
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto p-1.5">
          {results.length === 0 ? (
            <p className="px-3 py-6 text-center text-sm text-tertiary">{empty}</p>
          ) : (
            <ul
              id="search-results"
              role="listbox"
              aria-label="Results"
              className="flex flex-col gap-0.5"
            >
              {results.map((result, index) => {
                const Icon = result.kind === "proposal" ? FileText : MessageSquare;
                return (
                  <li
                    key={result.key}
                    id={`search-result-${String(index)}`}
                    role="option"
                    aria-selected={index === active}
                    // Mouse down, so the pick lands before the input blurs.
                    onMouseDown={(event) => {
                      event.preventDefault();
                      open(result);
                    }}
                    onMouseEnter={() => {
                      setActiveIndex(index);
                    }}
                    className={cn(
                      "flex cursor-pointer items-start gap-2.5 rounded-lg px-3 py-2",
                      index === active ? "bg-accent-subtle" : "hover:bg-surface-hover",
                    )}
                  >
                    <Icon
                      className="mt-0.5 size-4 shrink-0 text-accent-text"
                      aria-hidden
                    />
                    <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                      <span className="truncate text-sm text-primary">
                        {result.title}
                      </span>
                      {result.snippet ? (
                        <span className="line-clamp-2 text-caption text-tertiary">
                          {result.snippet}
                        </span>
                      ) : null}
                    </span>
                    <span className="eyebrow shrink-0 pt-0.5">
                      {result.kind === "proposal" ? "Proposal" : "Chat"}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        <p className="hairline-t px-4 py-2 text-caption text-disabled">{footer}</p>
      </div>
    </div>
  );
}
