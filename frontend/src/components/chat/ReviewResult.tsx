import * as React from "react";

import {
  AlertTriangle,
  Check,
  ChevronRight,
  ClipboardCopy,
  FileText,
  FileWarning,
  HelpCircle,
  Layers,
  ListChecks,
  Sparkles,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  type ActionPriority,
  type Readiness,
  type ReviewActionItem,
  type ReviewFinding,
  type ReviewResult as ReviewResultData,
  type ReviewSeverity,
} from "@/lib/conversations";
import { cn } from "@/lib/utils";

/**
 * The Vault | Review result
 * -----------------------------------------------------------------------------
 * A review is used, not read. The previous version of this component showed
 * fifty finding cards in one column, which is a faithful rendering of what the
 * backend produced and a poor rendering of what a person came here to do. Fifty
 * findings are usually eight tasks said in different places, and the eight
 * tasks are the deliverable.
 *
 * So the shape is four panels, in the order the work happens:
 *
 *   Overview   is it ready to send, how bad is it, what are the risks
 *   Checklist  what to actually do, grouped, ticked off as it is done
 *   Findings   the full detail, filterable, for when a task needs unpacking
 *   Documents  which file is the problem
 *
 * Findings are not deleted or hidden; they moved one click away. Everything
 * secondary is behind a disclosure, and evidence is behind two, because a
 * location chip is only wanted at the moment someone goes to fix the thing.
 *
 * The checklist remembers what has been ticked, per review, in localStorage. A
 * checklist that forgets on reload is not a checklist. The state is per
 * browser and never leaves it, which is the right scope for "I did this one".
 */

const SEVERITY_STYLE: Record<
  ReviewSeverity,
  { chip: string; rail: string; dot: string; label: string }
> = {
  critical: {
    chip: "bg-stop-bg text-stop border-stop-border",
    rail: "bg-stop",
    dot: "bg-stop",
    label: "Critical",
  },
  high: {
    chip: "bg-contested-bg text-contested border-contested-border",
    rail: "bg-contested",
    dot: "bg-contested",
    label: "High",
  },
  medium: {
    chip: "bg-warn-bg text-warn border-warn-border",
    rail: "bg-warn",
    dot: "bg-warn",
    label: "Medium",
  },
  low: {
    chip: "bg-surface-inset text-tertiary border-border",
    rail: "bg-border-strong",
    dot: "bg-border-strong",
    label: "Low",
  },
  info: {
    chip: "bg-surface-inset text-tertiary border-border",
    rail: "bg-border",
    dot: "bg-border",
    label: "Info",
  },
};

const PRIORITY_STYLE: Record<ActionPriority, { chip: string; label: string }> = {
  critical: {
    chip: "bg-stop-bg text-stop border-stop-border",
    label: "Critical",
  },
  high: {
    chip: "bg-contested-bg text-contested border-contested-border",
    label: "High",
  },
  medium: { chip: "bg-warn-bg text-warn border-warn-border", label: "Medium" },
  low: {
    chip: "bg-surface-inset text-tertiary border-border",
    label: "Low",
  },
};

/**
 * The verdict, in the reader's words rather than the schema's.
 *
 * `headline` answers the only question being asked, which is whether this can
 * be sent. The backend has already clamped the value against the severity
 * counts, so it can be shown as stated.
 */
const READINESS_STYLE: Record<
  Readiness,
  { label: string; headline: string; chip: string; bar: string }
> = {
  ready: {
    label: "Ready to send",
    headline: "Nothing was found that a reader would notice.",
    chip: "bg-ok-bg text-ok border-ok-border",
    bar: "bg-ok",
  },
  needs_edits: {
    label: "Needs edits",
    headline: "The shape is right, but corrections are needed first.",
    chip: "bg-warn-bg text-warn border-warn-border",
    bar: "bg-warn",
  },
  not_ready: {
    label: "Not ready to send",
    headline: "A reader would see a problem. Do not send this yet.",
    chip: "bg-contested-bg text-contested border-contested-border",
    bar: "bg-contested",
  },
  blocked: {
    label: "Blocked",
    headline: "Something essential is missing or contradictory.",
    chip: "bg-stop-bg text-stop border-stop-border",
    bar: "bg-stop",
  },
};

type Panel = "overview" | "actions" | "findings" | "documents";

export function ReviewResult({
  review,
  storageKey,
}: {
  review: ReviewResultData;
  /** Scopes the ticked-off state. One review, one key. */
  storageKey?: string;
}) {
  const all = React.useMemo(
    () => [...review.crossFindings, ...review.documentFindings],
    [review.crossFindings, review.documentFindings],
  );

  const findingsById = React.useMemo(() => {
    const map = new Map<string, ReviewFinding>();
    for (const finding of all) map.set(finding.id, finding);
    return map;
  }, [all]);

  const [done, toggle] = useChecklistState(storageKey, review.actionItems);

  // The checklist is the point, so it opens on the checklist whenever there is
  // one. Overview leads only when there is nothing to do.
  const [panel, setPanel] = React.useState<Panel>(
    review.actionItems.length > 0 ? "actions" : "overview",
  );

  const counts = countBySeverity(all);
  const completed = review.actionItems.filter((item) => done.has(item.id)).length;

  return (
    <div className="flex flex-col gap-4">
      <Verdict review={review} counts={counts} total={all.length} />

      <Tabs
        panel={panel}
        onChange={setPanel}
        counts={{
          actions: review.actionItems.length,
          findings: all.length,
          documents: review.documents.length || review.documentNames.length,
        }}
        progress={
          review.actionItems.length > 0
            ? { done: completed, total: review.actionItems.length }
            : undefined
        }
      />

      {panel === "overview" ? (
        <Overview review={review} findings={all} />
      ) : null}

      {panel === "actions" ? (
        <Checklist
          review={review}
          findingsById={findingsById}
          done={done}
          onToggle={toggle}
        />
      ) : null}

      {panel === "findings" ? (
        <Findings review={review} actionItems={review.actionItems} />
      ) : null}

      {panel === "documents" ? <Documents review={review} /> : null}
    </div>
  );
}

/* --------------------------------------------------------------- the verdict */

function Verdict({
  review,
  counts,
  total,
}: {
  review: ReviewResultData;
  counts: Map<ReviewSeverity, number>;
  total: number;
}) {
  // "No issues were found" is a claim about documents that were read. Saying
  // it when every one of them failed is the worst thing this view could do: it
  // reads as a clean bill of health for work that never happened.
  const nothingReviewed = review.reviewedCount === 0;
  const style = review.readiness ? READINESS_STYLE[review.readiness] : null;

  return (
    <section className="overflow-hidden rounded-xl border border-border bg-surface-raised">
      <div className={cn("h-1 w-full", style?.bar ?? "bg-border")} aria-hidden />

      <div className="flex flex-col gap-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <div className="flex flex-wrap items-center gap-2">
            {nothingReviewed ? (
              <span className="rounded-sm border border-stop-border bg-stop-bg px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-wide text-stop">
                Nothing reviewed
              </span>
            ) : style ? (
              <span
                className={cn(
                  "rounded-sm border px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-wide",
                  style.chip,
                )}
              >
                {style.label}
              </span>
            ) : null}

            <span className="text-caption text-tertiary">
              {nothingReviewed
                ? `${String(review.documentNames.length)} ${review.documentNames.length === 1 ? "file" : "files"} could not be processed`
                : `${String(total)} ${total === 1 ? "finding" : "findings"} across ${String(review.reviewedCount)} ${review.reviewedCount === 1 ? "document" : "documents"}`}
            </span>
          </div>

          <span data-numeric className="font-mono text-[11px] text-tertiary">
            {formatDuration(review.latencyMs)}
          </span>
        </div>

        <p className="text-base text-primary">
          {nothingReviewed
            ? "None of the uploaded documents could be read, so this is not a clean result."
            : (review.readinessRationale || style?.headline) ??
              "The findings below are what the review produced."}
        </p>

        {total > 0 ? <SeverityBar counts={counts} total={total} /> : null}

        {review.problems.length > 0 && !nothingReviewed ? (
          <p className="text-caption text-warn">
            {review.problems.length}{" "}
            {review.problems.length === 1 ? "file was" : "files were"} left out,
            so the review does not cover {review.problems.length === 1 ? "it" : "them"}.
          </p>
        ) : null}
      </div>
    </section>
  );
}

/**
 * Severity as proportion, then as counts.
 *
 * A bar answers "how bad" before any number is read. The chips underneath give
 * the exact figures for the reader who wants them.
 */
function SeverityBar({
  counts,
  total,
}: {
  counts: Map<ReviewSeverity, number>;
  total: number;
}) {
  const entries = [...counts];

  return (
    <div className="flex flex-col gap-2">
      <div
        className="flex h-1.5 w-full overflow-hidden rounded-full bg-surface-inset"
        role="img"
        aria-label={entries
          .map(([severity, count]) => `${String(count)} ${severity}`)
          .join(", ")}
      >
        {entries.map(([severity, count]) => (
          <div
            key={severity}
            className={SEVERITY_STYLE[severity].dot}
            style={{ width: `${String((count / total) * 100)}%` }}
          />
        ))}
      </div>

      <div className="flex flex-wrap gap-1.5">
        {entries.map(([severity, count]) => (
          <span
            key={severity}
            className={cn(
              "rounded-sm border px-1.5 py-0.5 font-mono text-[10px] font-medium tracking-wide",
              SEVERITY_STYLE[severity].chip,
            )}
          >
            {count} {SEVERITY_STYLE[severity].label.toLowerCase()}
          </span>
        ))}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------- the tabs */

function Tabs({
  panel,
  onChange,
  counts,
  progress,
}: {
  panel: Panel;
  onChange: (panel: Panel) => void;
  counts: { actions: number; findings: number; documents: number };
  progress?: { done: number; total: number };
}) {
  const tabs: { id: Panel; label: string; count?: number }[] = [
    { id: "overview", label: "Overview" },
    { id: "actions", label: "Checklist", count: counts.actions },
    { id: "findings", label: "Findings", count: counts.findings },
    { id: "documents", label: "Documents", count: counts.documents },
  ];

  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-border">
      <div role="tablist" className="flex flex-wrap">
        {tabs.map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={panel === tab.id}
            onClick={() => {
              onChange(tab.id);
            }}
            className={cn(
              "-mb-px border-b-2 px-3 py-2 text-sm transition-colors",
              panel === tab.id
                ? "border-brand-400 text-primary"
                : "border-transparent text-tertiary hover:text-secondary",
            )}
          >
            {tab.label}
            {tab.count !== undefined && tab.count > 0 ? (
              <span
                data-numeric
                className="ml-1.5 font-mono text-[10px] text-tertiary"
              >
                {tab.count}
              </span>
            ) : null}
          </button>
        ))}
      </div>

      {progress ? (
        <span data-numeric className="pb-2 font-mono text-[10px] text-tertiary">
          {progress.done} of {progress.total} done
        </span>
      ) : null}
    </div>
  );
}

/* --------------------------------------------------------------- the overview */

function Overview({
  review,
  findings,
}: {
  review: ReviewResultData;
  findings: readonly ReviewFinding[];
}) {
  // The worst few, one line each. Not a second findings list: three items is
  // what a person can hold before deciding whether to keep reading.
  const risks = findings
    .filter(
      (finding) =>
        finding.severity === "critical" || finding.severity === "high",
    )
    .slice(0, 3);

  return (
    <div className="flex flex-col gap-4">
      {review.executiveSummary ? (
        <Panel title="Summary">
          <p className="text-sm leading-relaxed text-secondary">
            {review.executiveSummary}
          </p>
          {review.synthesisSource === "derived" ? (
            <p className="mt-2 flex items-start gap-1.5 text-caption text-tertiary">
              <Sparkles className="mt-0.5 size-3 shrink-0" aria-hidden />
              {/* Said plainly. A reader deciding whether to trust a verdict
                  deserves to know it was assembled from the counts rather
                  than written. */}
              Assembled from the findings rather than written, because the
              written summary could not be validated. The findings themselves
              are unaffected.
            </p>
          ) : null}
        </Panel>
      ) : null}

      {risks.length > 0 ? (
        <Panel title="Main risks">
          <ul className="flex flex-col gap-2">
            {risks.map((finding) => (
              <li key={finding.id} className="flex items-start gap-2">
                <span
                  className={cn(
                    "mt-1.5 size-1.5 shrink-0 rounded-full",
                    SEVERITY_STYLE[finding.severity].dot,
                  )}
                  aria-hidden
                />
                <span className="text-sm text-secondary">
                  {finding.summary}
                  {finding.documentName ? (
                    <span className="text-tertiary"> · {finding.documentName}</span>
                  ) : null}
                </span>
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}

      {review.openQuestions.length > 0 ? (
        <Collapsible
          title="Still open"
          count={review.openQuestions.length}
          icon={<HelpCircle className="size-3.5" aria-hidden />}
          hint="Could not be settled from the documents or from research"
        >
          <div className="flex flex-col gap-2">
            {review.openQuestions.map((question, index) => (
              <div
                key={`${question.question}-${String(index)}`}
                className="rounded-lg border border-border bg-surface-raised px-3 py-2.5"
              >
                <p className="text-sm text-primary">{question.question}</p>
                {question.why ? (
                  <p className="mt-1 text-caption text-tertiary">{question.why}</p>
                ) : null}
                {question.locator ? (
                  <Locators locators={[question.locator]} />
                ) : null}
              </div>
            ))}
          </div>
        </Collapsible>
      ) : null}

      {review.problems.length > 0 ? (
        <Collapsible
          title="Not reviewed"
          count={review.problems.length}
          icon={<FileWarning className="size-3.5" aria-hidden />}
          hint="These files were left out, so the review does not cover them"
          defaultOpen
        >
          <div className="flex flex-col gap-2">
            {review.problems.map((problem, index) => (
              <div
                key={`${problem.name}-${String(index)}`}
                className="flex flex-wrap items-baseline gap-x-2 gap-y-1 rounded-lg border border-warn-border bg-warn-bg px-3 py-2"
              >
                <span className="text-sm font-medium text-primary">
                  {problem.name}
                </span>
                <span className="text-caption text-secondary">{problem.error}</span>
              </div>
            ))}
          </div>
        </Collapsible>
      ) : null}

      {review.narrative ? (
        <Collapsible
          title="The written review"
          icon={<FileText className="size-3.5" aria-hidden />}
          hint="The same review in prose, for reading or pasting elsewhere"
        >
          <div className="prose-answer rounded-lg border border-border bg-surface-inset px-4 py-3">
            {review.narrative.split(/\n{2,}/).map((paragraph, index) => (
              <p key={index} className="whitespace-pre-wrap">
                {paragraph.trim()}
              </p>
            ))}
          </div>
        </Collapsible>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------- the checklist */

function Checklist({
  review,
  findingsById,
  done,
  onToggle,
}: {
  review: ReviewResultData;
  findingsById: Map<string, ReviewFinding>;
  done: ReadonlySet<string>;
  onToggle: (id: string) => void;
}) {
  const covered = new Set(
    review.actionItems.flatMap((item) => item.findingIds),
  );
  const total = review.crossFindings.length + review.documentFindings.length;
  const uncovered = total - covered.size;

  if (review.actionItems.length === 0) {
    return (
      <p className="rounded-lg border border-border bg-surface-raised px-4 py-6 text-center text-sm text-tertiary">
        {total === 0
          ? "Nothing was found that needs doing."
          : "No checklist was produced for this review. The findings are under Findings."}
      </p>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-caption text-tertiary">
          Each task groups the findings that ask for the same change.
        </p>
        <CopyChecklist items={review.actionItems} done={done} />
      </div>

      <div className="flex flex-col gap-2">
        {review.actionItems.map((item) => (
          <ActionCard
            key={item.id}
            item={item}
            findingsById={findingsById}
            done={done.has(item.id)}
            onToggle={() => {
              onToggle(item.id);
            }}
          />
        ))}
      </div>

      {/* Silence here would read as "everything is covered". It is not always
          true, and the gap is exactly what a person would want to check. */}
      {uncovered > 0 ? (
        <p className="text-caption text-tertiary">
          {uncovered} {uncovered === 1 ? "finding is" : "findings are"} not part
          of any task, usually because {uncovered === 1 ? "it is" : "they are"}{" "}
          informational.{" "}
          {uncovered === 1 ? "It is" : "They are all"} under Findings.
        </p>
      ) : null}
    </div>
  );
}

function ActionCard({
  item,
  findingsById,
  done,
  onToggle,
}: {
  item: ReviewActionItem;
  findingsById: Map<string, ReviewFinding>;
  done: boolean;
  onToggle: () => void;
}) {
  const [open, setOpen] = React.useState(false);
  const style = PRIORITY_STYLE[item.priority];
  const related = item.findingIds
    .map((id) => findingsById.get(id))
    .filter((finding): finding is ReviewFinding => finding !== undefined);

  return (
    <article
      className={cn(
        "rounded-lg border bg-surface-raised transition-opacity",
        done ? "border-border-subtle opacity-55" : "border-border",
      )}
    >
      <div className="flex items-start gap-3 px-3 py-3">
        <button
          type="button"
          role="checkbox"
          aria-checked={done}
          aria-label={done ? `Mark "${item.title}" as not done` : `Mark "${item.title}" as done`}
          onClick={onToggle}
          className={cn(
            "mt-0.5 flex size-4 shrink-0 items-center justify-center rounded border transition-colors",
            done
              ? "border-ok-border bg-ok-bg text-ok"
              : "border-border-strong hover:border-brand-400",
          )}
        >
          {done ? <Check className="size-3" aria-hidden /> : null}
        </button>

        <button
          type="button"
          onClick={() => {
            setOpen((value) => !value);
          }}
          aria-expanded={open}
          className="flex min-w-0 flex-1 flex-col gap-1.5 text-left"
        >
          <div className="flex items-start gap-2">
            <ChevronRight
              className={cn(
                "mt-1 size-3.5 shrink-0 text-tertiary transition-transform",
                open && "rotate-90",
              )}
              aria-hidden
            />
            <span
              className={cn(
                "text-base font-medium text-primary",
                done && "line-through decoration-tertiary",
              )}
            >
              {item.title}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5 pl-5">
            <span
              className={cn(
                "rounded-sm border px-1.5 py-0.5 font-mono text-[10px] font-medium tracking-wide",
                style.chip,
              )}
            >
              {style.label}
            </span>
            <span data-numeric className="font-mono text-[10px] text-tertiary">
              {related.length} {related.length === 1 ? "finding" : "findings"}
            </span>
            {item.documentNames.map((name) => (
              <span
                key={name}
                className="max-w-[16rem] truncate text-caption text-secondary"
              >
                {name}
              </span>
            ))}
          </div>
        </button>
      </div>

      {open ? (
        <div className="animate-rise flex flex-col gap-3 border-t border-border-subtle px-3 py-3 pl-10">
          {item.whyItMatters ? (
            <Field label="Why it matters">{item.whyItMatters}</Field>
          ) : null}
          {item.whatToChange ? (
            <Field label="What needs to change">{item.whatToChange}</Field>
          ) : null}

          {related.length > 0 ? (
            <div className="flex flex-col gap-1.5">
              <span className="eyebrow text-tertiary">
                Findings behind this
              </span>
              <div className="flex flex-col gap-1.5">
                {related.map((finding) => (
                  <RelatedFinding key={finding.id} finding={finding} />
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </article>
  );
}

function Field({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1">
      <span className="eyebrow text-tertiary">{label}</span>
      <p className="text-sm leading-relaxed text-secondary">{children}</p>
    </div>
  );
}

/** One finding inside a task. Compact: the task already said the headline. */
function RelatedFinding({ finding }: { finding: ReviewFinding }) {
  return (
    <div className="flex gap-2 rounded-md border border-border-subtle bg-surface-inset px-2.5 py-2">
      <span
        className={cn(
          "mt-1.5 size-1.5 shrink-0 rounded-full",
          SEVERITY_STYLE[finding.severity].dot,
        )}
        aria-hidden
      />
      <div className="flex min-w-0 flex-col gap-1">
        <p className="text-sm text-secondary">{finding.summary}</p>
        <EvidenceDisclosure finding={finding} />
      </div>
    </div>
  );
}

/**
 * Copy the checklist as plain text.
 *
 * A review that has to be retyped into ClickUp or an email is a review that
 * gets retyped badly. This is not the CSV/JSON export the PRD scopes for the
 * report-upload flow; it is the cheapest thing that stops the retyping.
 */
function CopyChecklist({
  items,
  done,
}: {
  items: readonly ReviewActionItem[];
  done: ReadonlySet<string>;
}) {
  const [copied, setCopied] = React.useState(false);

  React.useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => {
      setCopied(false);
    }, 2000);
    return () => {
      window.clearTimeout(timer);
    };
  }, [copied]);

  return (
    <Button
      variant="ghost"
      size="sm"
      className="text-tertiary hover:text-primary"
      onClick={() => {
        const text = items
          .map((item) => {
            const mark = done.has(item.id) ? "[x]" : "[ ]";
            const where =
              item.documentNames.length > 0
                ? ` (${item.documentNames.join(", ")})`
                : "";
            return `${mark} ${item.title} [${item.priority}]${where}\n    ${item.whatToChange}`;
          })
          .join("\n\n");

        void navigator.clipboard.writeText(text).then(() => {
          setCopied(true);
        });
      }}
    >
      {copied ? (
        <Check className="size-3.5" aria-hidden />
      ) : (
        <ClipboardCopy className="size-3.5" aria-hidden />
      )}
      {copied ? "Copied" : "Copy checklist"}
    </Button>
  );
}

/* ---------------------------------------------------------------- the findings */

function Findings({
  review,
  actionItems,
}: {
  review: ReviewResultData;
  actionItems: readonly ReviewActionItem[];
}) {
  const [severity, setSeverity] = React.useState<ReviewSeverity | "all">("all");

  // Which task a finding belongs to, so the detail view can point back at the
  // checklist rather than stranding the reader in a list.
  const taskByFinding = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const item of actionItems) {
      for (const id of item.findingIds) map.set(id, item.title);
    }
    return map;
  }, [actionItems]);

  const matches = (finding: ReviewFinding) =>
    severity === "all" || finding.severity === severity;

  const cross = review.crossFindings.filter(matches);
  const perDocument = review.documentFindings.filter(matches);
  const present = new Set(
    [...review.crossFindings, ...review.documentFindings].map((f) => f.severity),
  );

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-1.5">
        <FilterChip
          active={severity === "all"}
          onClick={() => {
            setSeverity("all");
          }}
        >
          All
        </FilterChip>
        {(["critical", "high", "medium", "low", "info"] as const)
          .filter((level) => present.has(level))
          .map((level) => (
            <FilterChip
              key={level}
              active={severity === level}
              onClick={() => {
                setSeverity(level);
              }}
            >
              {SEVERITY_STYLE[level].label}
            </FilterChip>
          ))}
      </div>

      {cross.length > 0 ? (
        <Section
          icon={<Layers className="size-3.5" aria-hidden />}
          title="Across documents"
          hint="Only visible when the documents are read together"
        >
          {cross.map((finding) => (
            <FindingCard
              key={finding.id}
              finding={finding}
              task={taskByFinding.get(finding.id)}
            />
          ))}
        </Section>
      ) : null}

      {perDocument.length > 0 ? (
        <Section
          icon={<AlertTriangle className="size-3.5" aria-hidden />}
          title="In individual documents"
        >
          {perDocument.map((finding) => (
            <FindingCard
              key={finding.id}
              finding={finding}
              task={taskByFinding.get(finding.id)}
            />
          ))}
        </Section>
      ) : null}

      {cross.length === 0 && perDocument.length === 0 ? (
        <p className="rounded-lg border border-border bg-surface-raised px-4 py-6 text-center text-sm text-tertiary">
          Nothing at this severity.
        </p>
      ) : null}
    </div>
  );
}

function FilterChip({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cn(
        "rounded-full border px-2.5 py-0.5 text-caption transition-colors",
        active
          ? "border-brand-400 bg-surface-selected text-primary"
          : "border-border text-tertiary hover:text-secondary",
      )}
    >
      {children}
    </button>
  );
}

function FindingCard({
  finding,
  task,
}: {
  finding: ReviewFinding;
  task?: string;
}) {
  const style = SEVERITY_STYLE[finding.severity];

  return (
    <article className="flex overflow-hidden rounded-lg border border-border bg-surface-raised">
      {/* The rail carries severity without the eye having to read a word. */}
      <div className={cn("w-1 shrink-0", style.rail)} aria-hidden />

      <div className="flex min-w-0 flex-1 flex-col gap-2 px-3 py-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <span
            className={cn(
              "rounded-sm border px-1.5 py-0.5 font-mono text-[10px] font-medium tracking-wide",
              style.chip,
            )}
          >
            {style.label}
          </span>
          <span className="font-mono text-[10px] tracking-wide text-tertiary">
            {finding.category.replace(/_/g, " ")}
          </span>
          {finding.documentName ? (
            <span className="truncate text-caption text-secondary">
              {finding.documentName}
            </span>
          ) : null}
        </div>

        <p className="text-sm text-primary">{finding.summary}</p>

        {finding.recommendation ? (
          <p className="text-sm text-secondary">
            <span className="text-tertiary">Suggested: </span>
            {finding.recommendation}
          </p>
        ) : null}

        {task ? (
          <p className="flex items-center gap-1.5 text-caption text-tertiary">
            <ListChecks className="size-3" aria-hidden />
            {task}
          </p>
        ) : null}

        <EvidenceDisclosure finding={finding} />
      </div>
    </article>
  );
}

/**
 * Where this came from, collapsed.
 *
 * Locations and sources are wanted at exactly one moment: when someone goes to
 * fix the thing. Open by default they are a row of grey chips under every card
 * that the eye has to skip fifty times.
 */
function EvidenceDisclosure({ finding }: { finding: ReviewFinding }) {
  const [open, setOpen] = React.useState(false);
  const locators = [...new Set(finding.locators)];
  const count = locators.length + finding.evidence.length;

  if (count === 0) return null;

  return (
    <div className="flex flex-col gap-1.5">
      <button
        type="button"
        onClick={() => {
          setOpen((value) => !value);
        }}
        aria-expanded={open}
        className="flex items-center gap-1 self-start text-caption text-tertiary transition-colors hover:text-secondary"
      >
        <ChevronRight
          className={cn("size-3 transition-transform", open && "rotate-90")}
          aria-hidden
        />
        {open ? "Hide" : "Show"} {count} {count === 1 ? "location" : "locations"}
      </button>

      {open ? (
        <div className="animate-rise flex flex-col gap-1.5">
          {locators.length > 0 ? <Locators locators={locators} /> : null}

          {finding.evidence.map((item, index) => (
            <div
              key={`${item.title}-${String(index)}`}
              className="flex items-baseline gap-1.5 text-caption"
            >
              <span className="font-mono text-[10px] uppercase text-tertiary">
                {item.source}
              </span>
              {item.url ? (
                <a
                  href={item.url}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="truncate text-link hover:underline"
                >
                  {item.title}
                </a>
              ) : (
                <span className="truncate text-secondary">{item.title}</span>
              )}
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/* --------------------------------------------------------------- the documents */

function Documents({ review }: { review: ReviewResultData }) {
  const summaries =
    review.documents.length > 0
      ? review.documents
      : review.documentNames.map((name) => ({
          id: name,
          name,
          fileType: "",
          findingCount: 0,
          worstSeverity: null,
        }));

  return (
    <div className="flex flex-col gap-2">
      {summaries.map((document) => (
        <div
          key={document.id}
          className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 rounded-lg border border-border bg-surface-raised px-3 py-2.5"
        >
          <div className="flex min-w-0 items-center gap-2">
            <FileText className="size-3.5 shrink-0 text-tertiary" aria-hidden />
            <span className="truncate text-sm text-primary">{document.name}</span>
            {document.fileType ? (
              <span className="font-mono text-[10px] uppercase text-tertiary">
                {document.fileType}
              </span>
            ) : null}
          </div>

          <div className="flex items-center gap-2">
            {document.worstSeverity ? (
              <span
                className={cn(
                  "rounded-sm border px-1.5 py-0.5 font-mono text-[10px] font-medium tracking-wide",
                  SEVERITY_STYLE[document.worstSeverity].chip,
                )}
              >
                worst {SEVERITY_STYLE[document.worstSeverity].label.toLowerCase()}
              </span>
            ) : null}
            <span data-numeric className="font-mono text-[10px] text-tertiary">
              {document.findingCount}{" "}
              {document.findingCount === 1 ? "finding" : "findings"}
            </span>
          </div>
        </div>
      ))}

      {review.problems.map((problem, index) => (
        <div
          key={`${problem.name}-${String(index)}`}
          className="flex flex-wrap items-baseline gap-x-2 gap-y-1 rounded-lg border border-warn-border bg-warn-bg px-3 py-2.5"
        >
          <FileWarning className="size-3.5 shrink-0 text-warn" aria-hidden />
          <span className="text-sm font-medium text-primary">{problem.name}</span>
          <span className="text-caption text-secondary">{problem.error}</span>
        </div>
      ))}
    </div>
  );
}

/* ----------------------------------------------------------------- primitives */

function Panel({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="rounded-lg border border-border bg-surface-raised p-4">
      <span className="eyebrow text-tertiary">{title}</span>
      <div className="mt-2">{children}</div>
    </section>
  );
}

function Section({
  icon,
  title,
  hint,
  children,
}: {
  icon: React.ReactNode;
  title: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center gap-1.5 text-tertiary">
        {icon}
        <span className="eyebrow">{title}</span>
      </div>
      {hint ? <p className="text-caption text-tertiary">{hint}</p> : null}
      <div className="flex flex-col gap-2">{children}</div>
    </section>
  );
}

function Collapsible({
  title,
  count,
  icon,
  hint,
  defaultOpen = false,
  children,
}: {
  title: string;
  count?: number;
  icon: React.ReactNode;
  hint?: string;
  defaultOpen?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = React.useState(defaultOpen);

  return (
    <section className="flex flex-col gap-2">
      <button
        type="button"
        onClick={() => {
          setOpen((value) => !value);
        }}
        aria-expanded={open}
        className="flex items-center gap-1.5 self-start text-tertiary transition-colors hover:text-primary"
      >
        <ChevronRight
          className={cn("size-3.5 transition-transform", open && "rotate-90")}
          aria-hidden
        />
        {icon}
        <span className="eyebrow">{title}</span>
        {count !== undefined ? (
          <span data-numeric className="font-mono text-[10px]">
            {count}
          </span>
        ) : null}
      </button>

      {open ? (
        <div className="animate-rise flex flex-col gap-2">
          {hint ? <p className="text-caption text-tertiary">{hint}</p> : null}
          {children}
        </div>
      ) : null}
    </section>
  );
}

/** Where in the file this came from. Deduplicated: one page cited twice reads as noise. */
function Locators({ locators }: { locators: readonly string[] }) {
  const unique = [...new Set(locators)];

  return (
    <div className="flex flex-wrap gap-1">
      {unique.map((locator) => (
        <span
          key={locator}
          data-numeric
          className="rounded-sm border border-border bg-surface-inset px-1.5 py-0.5 font-mono text-[10px] text-tertiary"
        >
          {locator}
        </span>
      ))}
    </div>
  );
}

/* ----------------------------------------------------------------------- state */

/**
 * Which tasks have been ticked, remembered per review.
 *
 * localStorage rather than the conversation store: this is one person's
 * progress through one checklist in one browser, not part of the review, and
 * writing it into the conversation would mean rewriting a stored record on
 * every click. A blocked or full storage degrades to an in-memory checklist
 * for the session, which is what the previous behaviour was anyway.
 */
function useChecklistState(
  storageKey: string | undefined,
  items: readonly ReviewActionItem[],
): [ReadonlySet<string>, (id: string) => void] {
  const key = storageKey ? `vault:review:done:${storageKey}` : null;

  const [done, setDone] = React.useState<ReadonlySet<string>>(() => {
    if (!key) return new Set();
    try {
      const raw = window.localStorage.getItem(key);
      if (!raw) return new Set();
      const parsed: unknown = JSON.parse(raw);
      if (!Array.isArray(parsed)) return new Set();
      // Filtered against the items that exist, so a checklist that changed
      // shape does not carry ticks belonging to tasks that are gone.
      const known = new Set(items.map((item) => item.id));
      return new Set(
        parsed.filter(
          (id): id is string => typeof id === "string" && known.has(id),
        ),
      );
    } catch {
      return new Set();
    }
  });

  const toggle = React.useCallback(
    (id: string) => {
      setDone((current) => {
        const next = new Set(current);
        if (next.has(id)) next.delete(id);
        else next.add(id);

        if (key) {
          try {
            window.localStorage.setItem(key, JSON.stringify([...next]));
          } catch {
            // Quota or a locked-down profile. The tick still works for this
            // session; only the memory of it is lost.
          }
        }

        return next;
      });
    },
    [key],
  );

  return [done, toggle];
}

function countBySeverity(
  findings: readonly ReviewFinding[],
): Map<ReviewSeverity, number> {
  const counts = new Map<ReviewSeverity, number>();

  for (const finding of findings) {
    counts.set(finding.severity, (counts.get(finding.severity) ?? 0) + 1);
  }

  return counts;
}

function formatDuration(ms: number): string {
  if (ms <= 0) return "";
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return `${String(seconds)}s`;
  const minutes = Math.floor(seconds / 60);
  return `${String(minutes)}m ${String(seconds % 60)}s`;
}
