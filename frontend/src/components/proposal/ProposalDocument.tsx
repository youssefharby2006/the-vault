import * as React from "react";

import { AlertTriangle, FileText, Loader2 } from "lucide-react";

import type { ProposalSection } from "@/lib/proposal-api";
import { cn } from "@/lib/utils";

/**
 * The Vault | The written proposal
 * -----------------------------------------------------------------------------
 * Sections arrive one at a time and land as they finish. While one is being
 * written its text streams into place; when it completes, the streamed text is
 * replaced by the checked version, which is the same words plus whatever the
 * traceability check found.
 *
 * The flags are the point of showing this at all. A figure in the prose that
 * appears nowhere in the ledger is a commitment nobody made, in a document a
 * client signs. It is marked rather than removed, because whether the model
 * rounded a number or invented one is the consultant's call and not the
 * software's.
 *
 * Rendering is deliberately shallow: paragraphs, list items and markdown table
 * rows, and nothing else. A full markdown renderer here would invite the model
 * to reach for headings and emphasis that the exported document has no place
 * for.
 */

export function ProposalDocument({
  planned,
  sections,
  streaming,
  activeSectionId,
}: {
  /** The sections about to be written, in order, so the shape is visible
   *  before any of them exist. */
  planned: readonly { section_id: string; title: string }[];
  sections: readonly ProposalSection[];
  /** Partial text for the section currently being written. */
  streaming: string;
  activeSectionId: string | null;
}) {
  const done = new Map(sections.map((section) => [section.section_id, section]));

  // The document is read in document order even though it is written in
  // dependency order, so the Executive Summary appears first despite being
  // generated last.
  const ordered = [...planned].sort((a, b) => {
    const left = done.get(a.section_id)?.number ?? Number.MAX_SAFE_INTEGER;
    const right = done.get(b.section_id)?.number ?? Number.MAX_SAFE_INTEGER;
    return left - right;
  });

  const flagged = sections.reduce(
    (total, section) => total + section.untraceable.length,
    0,
  );

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <FileText className="size-3.5 text-tertiary" aria-hidden />
          <span className="eyebrow text-tertiary">The proposal</span>
        </div>
        <span data-numeric className="font-mono text-[10px] text-tertiary">
          {sections.length} of {planned.length} written
        </span>
      </div>

      {flagged > 0 ? (
        <p className="flex items-start gap-2 rounded-lg border border-warn-border bg-warn-bg px-3 py-2 text-caption text-primary">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warn" aria-hidden />
          {flagged} {flagged === 1 ? "figure" : "figures"} in the text
          {flagged === 1 ? " does" : " do"} not appear anywhere in your answers.
          They are marked below. Check each one before this goes out.
        </p>
      ) : null}

      {ordered.map((entry) => {
        const section = done.get(entry.section_id);
        const active = activeSectionId === entry.section_id;

        return (
          <SectionView
            key={entry.section_id}
            title={section?.title ?? entry.title}
            section={section}
            streaming={active ? streaming : ""}
            active={active}
          />
        );
      })}
    </div>
  );
}

function SectionView({
  title,
  section,
  streaming,
  active,
}: {
  title: string;
  section?: ProposalSection;
  streaming: string;
  active: boolean;
}) {
  const failed = section?.status === "failed";

  return (
    <section
      className={cn(
        "rounded-lg border bg-surface-raised px-4 py-3",
        failed
          ? "border-stop-border"
          : section?.untraceable.length
            ? "border-warn-border"
            : "border-border",
      )}
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-medium text-primary">{title}</h3>
        {active ? (
          <Loader2 className="size-3 animate-spin text-tertiary" aria-hidden />
        ) : null}
        {section?.shape_mismatch ? (
          <span className="font-mono text-[10px] text-tertiary">
            check the formatting
          </span>
        ) : null}
      </div>

      {failed ? (
        <p className="mt-2 text-sm text-secondary">
          This section could not be written. The rest of the proposal is
          unaffected, and it can be rewritten on its own.
        </p>
      ) : section ? (
        <Body body={section.body} shape={section.shape} flags={section.untraceable} />
      ) : streaming ? (
        <p className="mt-2 whitespace-pre-wrap text-sm text-tertiary">
          {streaming}
        </p>
      ) : (
        <p className="mt-2 text-caption text-tertiary">Not written yet.</p>
      )}

      {section && section.untraceable.length > 0 ? (
        <p className="mt-2 text-caption text-warn">
          Not in your answers: {section.untraceable.join(", ")}
        </p>
      ) : null}
    </section>
  );
}

/**
 * Paragraphs, bullets and tables. Nothing else.
 *
 * Figures the traceability check flagged are highlighted in place, so the
 * reader sees the sentence the number sits in rather than a list of numbers
 * detached from their meaning.
 */
function Body({
  body,
  shape,
  flags,
}: {
  body: string;
  shape: ProposalSection["shape"];
  flags: readonly string[];
}) {
  if (!body.trim()) {
    return <p className="mt-2 text-caption text-tertiary">Empty.</p>;
  }

  if (shape === "table") {
    const rows = body
      .split("\n")
      .map((line) => line.trim())
      .filter((line) => line.startsWith("|"))
      // The markdown separator row is scaffolding, not data.
      .filter((line) => !/^\|[\s|:-]+\|$/.test(line))
      .map((line) =>
        line
          .replace(/^\||\|$/g, "")
          .split("|")
          .map((cell) => cell.trim()),
      );

    if (rows.length === 0) {
      return <p className="mt-2 whitespace-pre-wrap text-sm text-secondary">{body}</p>;
    }

    const [header, ...rest] = rows;

    return (
      <div className="mt-2 overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          <thead>
            <tr>
              {header?.map((cell, index) => (
                <th
                  key={index}
                  className="border-b border-border py-1.5 pr-4 text-left font-medium text-tertiary"
                >
                  {cell}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rest.map((row, rowIndex) => (
              <tr key={rowIndex}>
                {row.map((cell, index) => (
                  <td
                    key={index}
                    className="border-b border-border-subtle py-1.5 pr-4 align-top text-secondary"
                  >
                    <Marked text={cell} flags={flags} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }

  if (shape === "bullets") {
    const items = body
      .split("\n")
      .map((line) => line.trim())
      .filter((line) => line.startsWith("- "))
      .map((line) => line.slice(2));

    if (items.length === 0) {
      return <p className="mt-2 whitespace-pre-wrap text-sm text-secondary">{body}</p>;
    }

    return (
      <ul className="mt-2 flex list-disc flex-col gap-1 pl-5">
        {items.map((item, index) => (
          <li key={index} className="text-sm text-secondary">
            <Marked text={item} flags={flags} />
          </li>
        ))}
      </ul>
    );
  }

  return (
    <div className="mt-2 flex flex-col gap-2">
      {body.split(/\n{2,}/).map((paragraph, index) => (
        <p key={index} className="text-sm leading-relaxed text-secondary">
          <Marked text={paragraph.trim()} flags={flags} />
        </p>
      ))}
    </div>
  );
}

/** Highlights the flagged figures where they sit, rather than listing them. */
function Marked({ text, flags }: { text: string; flags: readonly string[] }) {
  if (flags.length === 0) return <>{text}</>;

  // Longest first, so "12 weeks" wins over a bare "12" if both were flagged.
  const ordered = [...flags].sort((a, b) => b.length - a.length);
  const pattern = new RegExp(`(${ordered.map(escape).join("|")})`, "gi");
  const parts = text.split(pattern);

  return (
    <>
      {parts.map((part, index) =>
        ordered.some((flag) => flag.toLowerCase() === part.toLowerCase()) ? (
          <mark
            key={index}
            className="rounded-sm bg-warn-bg px-0.5 text-warn"
            title="This figure does not appear in your answers"
          >
            {part}
          </mark>
        ) : (
          <React.Fragment key={index}>{part}</React.Fragment>
        ),
      )}
    </>
  );
}

function escape(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
