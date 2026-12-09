import * as React from "react";
import { AlertTriangle, ExternalLink, Paperclip } from "lucide-react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import { VaultMark } from "@/assets/brand/VaultMark";
import { ReviewResult } from "./ReviewResult";
import { formatBytes } from "@/components/upload/upload-config";
import type {
  ConversationMessage,
  ConversationSource,
  MessageAttachment,
  ReviewResult as ReviewResultData,
} from "@/lib/conversations";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

/** A user or assistant message in the shared conversation model. */
export function ChatMessage({
  message,
  streaming = false,
}: {
  message: ConversationMessage;
  /** The answer is still arriving, so the citation list is held back. */
  streaming?: boolean;
}) {
  return message.author === "user" ? (
    <UserMessage body={message.body} attachment={message.attachment} />
  ) : (
    <AssistantMessage
      id={message.id}
      body={message.body}
      sources={message.sources}
      error={message.error}
      streaming={streaming}
      review={message.review}
    />
  );
}

function UserMessage({
  body,
  attachment,
}: {
  body: string;
  attachment?: MessageAttachment;
}) {
  return (
    <div className="flex animate-rise justify-end">
      <div
        className={cn(
          "max-w-[85%] rounded-2xl rounded-br-md border border-border",
          "bg-surface-raised px-4 py-2.5 text-base text-primary",
          "shadow-xs",
        )}
      >
        {/* Inside the bubble rather than floating above it, so the file reads
            as part of what was sent instead of a separate event that happened
            to land nearby. The rule below it does the joining. */}
        {attachment ? <AttachedToMessage attachment={attachment} /> : null}

        {splitParagraphs(body).map((paragraph, index) => (
          <p key={index} className={index > 0 ? "mt-3" : undefined}>
            {paragraph}
          </p>
        ))}
      </div>
    </div>
  );
}

function AttachedToMessage({ attachment }: { attachment: MessageAttachment }) {
  return (
    <div className="mb-2.5 flex items-center gap-2 border-b border-border pb-2.5">
      <Paperclip className="size-3.5 shrink-0 text-tertiary" aria-hidden />
      <span className="min-w-0 truncate text-sm text-secondary">
        {attachment.name}
      </span>
      {attachment.size > 0 ? (
        <span
          data-numeric
          className="shrink-0 font-mono text-[11px] text-tertiary"
        >
          {formatBytes(attachment.size)}
        </span>
      ) : null}
    </div>
  );
}

function AssistantMessage({
  id,
  body,
  sources,
  error,
  streaming = false,
  review,
}: {
  id: string;
  body: string;
  sources?: readonly ConversationSource[];
  /** Set when the turn did not finish. The body is what was delivered first. */
  error?: string;
  /**
   * Still arriving. The citation list waits for the end, because a list of
   * evidence sitting above half an answer reads as evidence for a claim that
   * has not been made yet. The markers inside the text do not wait: they are
   * read as the sentence is read, and a `[1]` that cannot say what it stands
   * for is a worse footnote than no footnote.
   */
  streaming?: boolean;
  review?: ReviewResultData;
}) {
  const sourceByMarker = new Map(
    sources?.map((source) => [source.marker, source] as const),
  );

  const markdownComponents: Components = {
    a: MarkdownLink,
    h1: ({ children }) => <h1>{renderWithMarkers(children, sourceByMarker)}</h1>,
    h2: ({ children }) => <h2>{renderWithMarkers(children, sourceByMarker)}</h2>,
    h3: ({ children }) => <h3>{renderWithMarkers(children, sourceByMarker)}</h3>,
    h4: ({ children }) => <h4>{renderWithMarkers(children, sourceByMarker)}</h4>,
    h5: ({ children }) => <h5>{renderWithMarkers(children, sourceByMarker)}</h5>,
    h6: ({ children }) => <h6>{renderWithMarkers(children, sourceByMarker)}</h6>,
    p: ({ children }) => <p>{renderWithMarkers(children, sourceByMarker)}</p>,
    li: ({ children }) => <li>{renderWithMarkers(children, sourceByMarker)}</li>,
    td: ({ children }) => <td>{renderWithMarkers(children, sourceByMarker)}</td>,
    th: ({ children }) => <th>{renderWithMarkers(children, sourceByMarker)}</th>,
  };

  return (
    <div className="flex animate-rise gap-3 sm:gap-4">
      <VaultMark size={20} className="mt-1 shrink-0 text-accent" aria-hidden />

      <div className="min-w-0 flex-1">
        {review ? (
          // The structure is the answer. Its prose form is inside, collapsed,
          // rather than rendered here where it would bury the findings.
          //
          // The message id scopes the checklist's ticked-off state, so two
          // reviews in one conversation keep their own progress and a reload
          // does not lose it.
          <ReviewResult review={review} storageKey={id} />
        ) : (
          <div className="prose-answer">
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={markdownComponents}
            >
              {body}
            </ReactMarkdown>
          </div>
        )}

        {/* Before the sources, because it changes how they should be read: a
            citation list on a truncated answer is the evidence for the part
            that arrived, not for the part that did not. */}
        {error ? <IncompleteAnswer /> : null}

        {!streaming && sources?.length ? <SourceList sources={sources} /> : null}
      </div>
    </div>
  );
}

/**
 * Marks an answer that stopped early.
 *
 * The reason is deliberately not shown. "RuntimeError" or
 * "client_disconnected" is an operator's word, it is in the log and in the
 * message row, and putting it here would trade a sentence a consultant can act
 * on for one they cannot. What matters to them is that this is not the whole
 * answer, which is exactly the thing that must never be inferred wrongly.
 */
function IncompleteAnswer() {
  return (
    <p
      role="status"
      className={cn(
        "mt-3 flex items-start gap-2 rounded-md border px-3 py-2",
        "border-warn-border bg-warn-bg text-caption text-warn",
      )}
    >
      <AlertTriangle className="mt-px size-3.5 shrink-0" aria-hidden />
      <span>
        This answer stopped before it finished. Ask again to get a complete one.
      </span>
    </p>
  );
}

function MarkdownLink({ href, children }: React.ComponentPropsWithoutRef<"a">) {
  const url = safeHttpUrl(href);
  if (!url) return <span>{children}</span>;

  const text = plainText(children).trim();
  const label = isUrlLabel(text, url) ? titleFromUrl(url) : children;

  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      title={url}
      className="inline-flex items-baseline gap-1 font-medium text-accent-text underline decoration-accent-border underline-offset-3 hover:text-accent"
    >
      <span>{label}</span>
      <ExternalLink className="inline size-3 shrink-0" aria-hidden />
    </a>
  );
}

function SourceList({ sources }: { sources: readonly ConversationSource[] }) {
  const groups = groupSources(sources);

  return (
    <div className="mt-5 flex flex-col gap-2 border-t border-border pt-4">
      <span className="eyebrow">Sources</span>
      <ul className="flex flex-col gap-2">
        {groups.map((group) => (
          <li key={group.key} className="flex items-start gap-2">
            <div className="flex shrink-0 flex-wrap gap-1 pt-0.5">
              {group.markers.map((marker) => (
                <span
                  key={marker}
                  aria-hidden
                  className={markerChip(
                    // One page can be cited as both: the corpus copy and a
                    // fresh fetch of it. Each chip keeps its own provenance.
                    group.sources.find((item) => item.marker === marker)?.source,
                  )}
                >
                  [{marker}]
                </span>
              ))}
            </div>
            <SourceLink sources={group.sources} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function SourceLink({ sources }: { sources: readonly ConversationSource[] }) {
  const source = sources[0];
  if (!source) return null;

  const url = safeHttpUrl(source.url);
  const title = sourceTitle(source, url);
  const hostname = url ? hostnameFromUrl(url) : null;
  const sourceTypes = [
    ...new Set(
      sources
        .map((item) => item.source)
        .filter((type): type is "internal" | "external" => Boolean(type)),
    ),
  ];
  const details = [
    source.source_pipeline === "notion" ? "Notion" : null,
    source.source_pipeline === "clickup" ? "ClickUp" : null,
    hostname && title !== hostname ? hostname : null,
    !url ? source.section : null,
  ].filter((detail): detail is string => Boolean(detail));

  return (
    <div className="min-w-0 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        {url ? (
          <a
            href={url}
            target="_blank"
            rel="noreferrer"
            title={url}
            className="group inline-flex max-w-full items-center gap-1.5 font-medium text-accent-text underline decoration-accent-border underline-offset-3 hover:text-accent"
          >
            <span className="truncate">{title}</span>
            <ExternalLink className="size-3 shrink-0" aria-hidden />
          </a>
        ) : (
          <div className="font-medium text-secondary">{title}</div>
        )}
        {sourceTypes.map((type) => (
          <SourceType key={type} source={type} />
        ))}
      </div>
      {details.length > 0 ? (
        <div className="text-tertiary">{details.join(" · ")}</div>
      ) : null}
    </div>
  );
}

function SourceType({ source }: { source: "internal" | "external" }) {
  return (
    <span className="eyebrow text-tertiary">
      {source === "internal" ? "Internal" : "External"}
    </span>
  );
}

/**
 * One `[n]` in the middle of a sentence.
 *
 * The number and nothing else. A marker reading `[1 · Internal]` puts four
 * extra words inside a sentence that already carries two of them on a
 * procedural answer and more when sources disagree, and the sentence stops
 * being readable. Where it came from belongs on hover, not in the prose.
 *
 * Internal and external stay distinguishable without words: the same two tones
 * ProvenanceBadge uses, so a marker and the badge above it never disagree
 * about what internal looks like.
 */
function markerChip(kind: "internal" | "external" | undefined): string {
  return cn(
    "inline-flex h-4 min-w-4 shrink-0 items-center justify-center rounded-xs px-1",
    "border align-baseline font-mono text-[10px] font-medium",
    kind === "external"
      ? "border-external-border bg-external-bg text-external"
      : kind === "internal"
        ? "border-internal-border bg-internal-bg text-internal"
        : // Neither known: the accent, which claims nothing about provenance.
          "border-citation-border bg-citation-subtle text-citation-text",
  );
}

function CitationMarker({
  marker,
  citation,
}: {
  marker: number;
  citation?: ConversationSource;
}) {
  const kind = citation?.source;
  const kindLabel = kind === "external" ? "External" : "Internal";
  const url = citation ? safeHttpUrl(citation.url) : null;
  const name = citation ? sourceTitle(citation, url) : null;

  const chip = cn(markerChip(kind), url && "cursor-pointer hover:brightness-110");

  const label = name
    ? `Citation ${String(marker)}, ${kindLabel} source: ${name}`
    : `Citation ${String(marker)}`;

  // A citation with no reachable address is still a citation: an uploaded
  // report has none, and a dead link would be worse than plain text.
  const body = url ? (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      aria-label={label}
      className={cn(chip, "no-underline")}
    >
      [{marker}]
    </a>
  ) : (
    <span aria-label={label} className={chip}>
      [{marker}]
    </span>
  );

  // Nothing to say beyond the number, so nothing to hover.
  if (!citation) return body;

  return (
    // Markers sit side by side, and a hoverable tooltip keeps a grace area
    // between trigger and content that swallows the neighbouring marker. The
    // content has nothing to click, so there is nothing to travel to.
    <Tooltip disableHoverableContent>
      <TooltipTrigger asChild>{body}</TooltipTrigger>
      <TooltipContent className="max-w-xs">
        <span className="block font-medium">{name}</span>
        <span className="block text-xs opacity-80">
          {kindLabel}
          {url ? ` · ${url}` : ""}
        </span>
      </TooltipContent>
    </Tooltip>
  );
}

interface SourceGroup {
  key: string;
  sources: ConversationSource[];
  markers: number[];
}

function groupSources(sources: readonly ConversationSource[]): SourceGroup[] {
  const groups = new Map<string, SourceGroup>();

  for (const source of sources) {
    const url = safeHttpUrl(source.url);
    const documentKey = url
      ? `url:${canonicalUrl(url)}`
      : `source:${source.title.trim().toLocaleLowerCase()}:${
          source.section?.trim().toLocaleLowerCase() ?? ""
        }`;
    const key = `${source.source_pipeline ?? ""}:${documentKey}`;
    const existing = groups.get(key);

    if (existing) {
      existing.sources.push(source);
      if (!existing.markers.includes(source.marker)) {
        existing.markers.push(source.marker);
      }
      continue;
    }

    groups.set(key, {
      key,
      sources: [source],
      markers: [source.marker],
    });
  }

  return [...groups.values()];
}

function renderWithMarkers(
  children: React.ReactNode,
  sources: ReadonlyMap<number, ConversationSource>,
): React.ReactNode {
  return React.Children.map(children, (child) => {
    if (typeof child === "string") {
      return child.split(/\[(\d+)\]/g).map((segment, index) => {
        if (index % 2 === 0) return segment;

        const marker = Number(segment);
        return (
          <CitationMarker
            key={`${String(marker)}-${String(index)}`}
            marker={marker}
            citation={sources.get(marker)}
          />
        );
      });
    }

    if (
      React.isValidElement<{ children?: React.ReactNode }>(child) &&
      child.type !== "code" &&
      child.type !== "a"
    ) {
      return React.cloneElement(
        child,
        undefined,
        renderWithMarkers(child.props.children, sources),
      );
    }

    return child;
  });
}

function splitParagraphs(body: string): string[] {
  return body.split(/\n{2,}/).map((part) => part.trim());
}

function sourceTitle(source: ConversationSource, url: string | null): string {
  const title = source.title.trim();
  if (!url || (title && !isUrlLabel(title, url)))
    return title || "Untitled source";
  return titleFromUrl(url);
}

function titleFromUrl(value: string): string {
  const url = new URL(value);
  const segment = url.pathname.split("/").filter(Boolean).at(-1);
  if (!segment) return hostnameFromUrl(value);

  let decoded = segment;
  try {
    decoded = decodeURIComponent(segment);
  } catch {
    // A malformed escape should not make an otherwise valid source unrenderable.
  }

  decoded = decoded
    .replace(/\.[a-z0-9]{1,8}$/i, "")
    .replace(/[-_]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();

  return decoded
    ? decoded.charAt(0).toLocaleUpperCase() + decoded.slice(1)
    : hostnameFromUrl(value);
}

function isUrlLabel(label: string, url: string): boolean {
  const parsedLabel = safeHttpUrl(label);
  return parsedLabel !== null && canonicalUrl(parsedLabel) === canonicalUrl(url);
}

function canonicalUrl(value: string): string {
  const url = new URL(value);
  url.hash = "";
  url.hostname = url.hostname.toLocaleLowerCase();
  if (url.pathname.length > 1) url.pathname = url.pathname.replace(/\/+$/, "");
  return url.toString();
}

function hostnameFromUrl(value: string): string {
  return new URL(value).hostname.replace(/^www\./i, "");
}

function plainText(children: React.ReactNode): string {
  return React.Children.toArray(children)
    .map((child) =>
      typeof child === "string" || typeof child === "number" ? child : "",
    )
    .join("");
}

function safeHttpUrl(value: string | null | undefined): string | null {
  if (!value) return null;

  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:"
      ? url.toString()
      : null;
  } catch {
    return null;
  }
}
