import * as React from "react";

import {
  AlertTriangle,
  Check,
  ChevronRight,
  ShieldCheck,
  Sparkles,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import type {
  DraftClaim,
  DraftOutcome,
  PlanRisk,
  ProposalFact,
  ProposalPlan,
} from "@/lib/proposal-api";
import { cn } from "@/lib/utils";

/**
 * The Vault | Proposal plan and draft views
 * -----------------------------------------------------------------------------
 * The last cheap moment to notice the proposal is wrong. Fixing a scope here
 * costs a sentence; fixing it after thirteen sections are written costs the
 * generation.
 *
 * The design rule for both views on this page is the same: **never show a value
 * without saying where it came from.** A plan that lists "Timeline: 8 weeks"
 * next to "Client: Northwind" reads as though both were agreed, and one of them
 * may be something a model proposed that nobody has looked at. So provenance is
 * not a detail behind a disclosure here, it is on the row.
 *
 * Two states are reported separately and deliberately:
 *
 *   ready       every required slot has an answer
 *   exportable  everything Vault wrote has been read
 *
 * They are different questions and a screen that merges them into one green
 * tick is lying about the second.
 */

const ORIGIN_LABEL: Record<ProposalFact["origin"], string> = {
  from_document: "from the brief",
  from_user: "you said",
  from_vault: "from the Vault",
  model_assumed: "drafted by Vault",
};

const SEVERITY_STYLE: Record<PlanRisk["severity"], string> = {
  high: "border-stop-border bg-stop-bg text-stop",
  medium: "border-warn-border bg-warn-bg text-warn",
  low: "border-border bg-surface-inset text-tertiary",
};

const VERDICT_STYLE: Record<DraftClaim["verdict"], { chip: string; label: string }> =
  {
    supported: {
      chip: "border-ok-border bg-ok-bg text-ok",
      label: "supported",
    },
    contradicted: {
      chip: "border-stop-border bg-stop-bg text-stop",
      label: "contradicted",
    },
    unsettled: {
      chip: "border-border bg-surface-inset text-tertiary",
      label: "not settled",
    },
  };

/* -------------------------------------------------------------- the plan */

export function ProposalPlanView({
  plan,
  labels,
  onConfirm,
  busy,
}: {
  plan: ProposalPlan;
  /** slot_id to human label. Gap lists name things, not identifiers. */
  labels: ReadonlyMap<string, string>;
  onConfirm: (factId: string) => void;
  busy: boolean;
}) {
  const name = (slotId: string) => labels.get(slotId) ?? slotId;

  return (
    <div className="flex flex-col gap-4">
      <Verdict plan={plan} name={name} />

      {plan.risks.length > 0 ? (
        <section className="flex flex-col gap-2">
          <span className="eyebrow text-tertiary">Before you send this</span>
          {plan.risks.map((risk, index) => (
            <Risk key={`${risk.kind}-${String(index)}`} risk={risk} />
          ))}
        </section>
      ) : null}

      <section className="flex flex-col gap-2">
        <span className="eyebrow text-tertiary">What it will say</span>
        {plan.entries.map((entry) => (
          <div
            key={entry.slot_id}
            className={cn(
              "rounded-lg border bg-surface-raised px-3 py-2.5",
              entry.all_unread ? "border-warn-border" : "border-border",
            )}
          >
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-sm font-medium text-primary">
                {entry.label}
              </span>
              {entry.commitment ? (
                <span className="font-mono text-[10px] text-warn">binding</span>
              ) : null}
              {entry.status === "deferred" ? (
                <span className="font-mono text-[10px] text-tertiary">
                  deferred
                </span>
              ) : null}
            </div>

            <div className="mt-1.5 flex flex-col gap-1.5">
              {entry.facts.map((fact) => (
                <PlanFact
                  key={fact.fact_id}
                  fact={fact}
                  onConfirm={onConfirm}
                  busy={busy}
                />
              ))}
            </div>
          </div>
        ))}
      </section>

      {plan.blocking.length > 0 ? (
        <p className="text-caption text-tertiary">
          Still needed: {plan.blocking.map(name).join(", ")}.
        </p>
      ) : null}
    </div>
  );
}

function Verdict({
  plan,
  name,
}: {
  plan: ProposalPlan;
  name: (slotId: string) => string;
}) {
  const blocked = plan.unread.length;

  return (
    <section
      className={cn(
        "flex flex-col gap-2 rounded-xl border p-4",
        plan.exportable && plan.ready
          ? "border-ok-border bg-ok-bg"
          : "border-border bg-surface-raised",
      )}
    >
      <div className="flex items-center gap-2">
        {plan.exportable && plan.ready ? (
          <ShieldCheck className="size-4 text-ok" aria-hidden />
        ) : (
          <AlertTriangle className="size-4 text-warn" aria-hidden />
        )}
        <span className="eyebrow">Proposal plan</span>
      </div>

      <p className="text-base text-primary">
        {!plan.ready
          ? `${String(plan.blocking.length)} required ${plan.blocking.length === 1 ? "answer is" : "answers are"} still missing.`
          : blocked > 0
            ? `Everything is answered, but ${String(blocked)} ${blocked === 1 ? "value was" : "values were"} drafted by Vault and not yet read.`
            : "Everything is answered and everything Vault drafted has been read."}
      </p>

      {plan.recommended.length > 0 ? (
        <p className="text-caption text-tertiary">
          Not required, but worth having: {plan.recommended.map(name).join(", ")}.
        </p>
      ) : null}
    </section>
  );
}

/**
 * One value, with where it came from on the same line.
 *
 * A drafted value gets a Confirm button rather than a tick, because reading it
 * is the action that clears the export gate and the button is what makes that
 * visible.
 */
function PlanFact({
  fact,
  onConfirm,
  busy,
}: {
  fact: ProposalFact;
  onConfirm: (factId: string) => void;
  busy: boolean;
}) {
  const unread = fact.origin === "model_assumed" && !fact.confirmed;

  return (
    <div className="flex items-start justify-between gap-3">
      <div className="flex min-w-0 flex-col">
        <span className="text-sm text-secondary">{fact.value}</span>
        <span className="font-mono text-[10px] text-tertiary">
          {ORIGIN_LABEL[fact.origin]}
          {fact.evidence ? `, ${fact.evidence}` : ""}
          {fact.origin === "model_assumed" && fact.confirmed ? ", read" : ""}
        </span>
      </div>

      {unread ? (
        <Button
          size="sm"
          variant="ghost"
          disabled={busy}
          className="shrink-0 text-tertiary hover:text-primary"
          onClick={() => {
            onConfirm(fact.fact_id);
          }}
        >
          <Check className="size-3.5" aria-hidden />
          Confirm
        </Button>
      ) : null}
    </div>
  );
}

function Risk({ risk }: { risk: PlanRisk }) {
  const [open, setOpen] = React.useState(false);

  return (
    <div className="rounded-lg border border-border bg-surface-raised">
      <button
        type="button"
        onClick={() => {
          setOpen((value) => !value);
        }}
        aria-expanded={open}
        className="flex w-full items-start gap-2 px-3 py-2.5 text-left"
      >
        <span
          className={cn(
            "mt-0.5 shrink-0 rounded-sm border px-1.5 py-0.5 font-mono text-[10px] font-medium",
            SEVERITY_STYLE[risk.severity],
          )}
        >
          {risk.severity}
        </span>
        <span className="min-w-0 flex-1 text-sm text-primary">
          {risk.summary}
        </span>
        <ChevronRight
          className={cn(
            "mt-0.5 size-3.5 shrink-0 text-tertiary transition-transform",
            open && "rotate-90",
          )}
          aria-hidden
        />
      </button>

      {open && risk.suggestion ? (
        <p className="animate-rise border-t border-border-subtle px-3 py-2 pl-11 text-sm text-secondary">
          {risk.suggestion}
        </p>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------- the draft */

/**
 * What Vault proposed, and what checking it found.
 *
 * The contradicted claims are shown, not hidden. A statement that was dropped
 * because the evidence disagreed is the most useful thing here: it is the
 * difference between a proposal that was checked and one that merely sounds
 * confident.
 */
export function DraftOutcomeView({ draft }: { draft: DraftOutcome }) {
  const dropped = draft.claims.filter(
    (claim) => claim.verdict === "contradicted",
  ).length;

  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border bg-surface-inset px-3 py-2.5">
      <div className="flex items-center gap-1.5">
        <Sparkles className="size-3.5 text-tertiary" aria-hidden />
        <span className="eyebrow text-tertiary">Drafted by Vault</span>
      </div>

      {draft.refused ? (
        <p className="text-sm text-secondary">{draft.refused}</p>
      ) : (
        <ul className="flex flex-col gap-1.5">
          {draft.facts.map((fact) => (
            <li key={fact.fact_id} className="text-sm text-primary">
              {fact.value}
            </li>
          ))}
        </ul>
      )}

      {draft.claims.length > 0 ? (
        <div className="flex flex-col gap-1.5 border-t border-border-subtle pt-2">
          <span className="eyebrow text-tertiary">What was checked</span>
          {draft.claims.map((claim) => (
            <Claim key={claim.claim} claim={claim} />
          ))}
        </div>
      ) : null}

      <p className="text-caption text-tertiary">
        {dropped > 0
          ? `${String(dropped)} suggestion${dropped === 1 ? " was" : "s were"} dropped because the evidence disagreed. `
          : ""}
        {draft.refused
          ? "This is still yours to answer."
          : "Read these on the plan screen before the proposal is written."}
      </p>
    </div>
  );
}

function Claim({ claim }: { claim: DraftClaim }) {
  const style = VERDICT_STYLE[claim.verdict];

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-start gap-2">
        <span
          className={cn(
            "mt-0.5 shrink-0 rounded-sm border px-1.5 py-0.5 font-mono text-[10px]",
            style.chip,
          )}
        >
          {style.label}
        </span>
        <span className="min-w-0 text-caption text-secondary">
          {claim.claim}
        </span>
      </div>

      {claim.evidence.length > 0 ? (
        <div className="flex flex-wrap gap-x-3 pl-[4.5rem]">
          {claim.evidence.slice(0, 3).map((item, index) => (
            <span
              key={`${item.title}-${String(index)}`}
              className="text-caption text-tertiary"
            >
              {item.url ? (
                <a
                  href={item.url}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="text-link hover:underline"
                >
                  {item.title}
                </a>
              ) : (
                item.title
              )}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}
