import * as React from "react";

import { useNavigate, useSearchParams } from "react-router-dom";

import {
  ArrowUp,
  Check,
  ClipboardCheck,
  Download,
  ShieldCheck,
  FileUp,
  Loader2,
  PenLine,
  RotateCcw,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";

import { VaultMark } from "@/assets/brand/VaultMark";
import { ProposalChecklist } from "@/components/proposal/ProposalChecklist";
import { ProposalDocument } from "@/components/proposal/ProposalDocument";
import { ProposalEditor } from "@/components/proposal/ProposalEditor";
import { ReviewProgress } from "@/components/chat/ReviewProgress";
import { ReviewResult } from "@/components/chat/ReviewResult";
import {
  DraftOutcomeView,
  ProposalPlanView,
} from "@/components/proposal/ProposalPlanView";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { formatBytes } from "@/components/upload/upload-config";
import { useDocumentTitle } from "@/hooks";
import type { ReviewResult as ReviewResultData } from "@/lib/conversations";
import { reviewDocuments } from "@/lib/review-api";
import {
  ProposalError,
  canExport,
  asPlainText,
  confirmFact,
  draftSlot,
  setSlotOverride,
  draftableSlotIds,
  fetchPlan,
  isPlanReady,
  editProposal,
  exportProposal,
  generateProposal,
  startProposal,
  unconfirmedFacts,
  writtenSections,
  takeTurn,
  type DraftOutcome,
  type EditOutcome,
  type ProposalFact,
  type ProposalPlan,
  type ProposalProgress,
  type ProposalSection,
  type ProposalState,
  type TranscriptEntry,
} from "@/lib/proposal-api";
import {
  NEW_PROPOSAL_PATH,
  deleteProposal,
  findProposal,
  saveProposal,
} from "@/lib/proposals";
import { saveFile } from "@/lib/download";
import { cn } from "@/lib/utils";

/**
 * The Vault | Proposal builder
 * -----------------------------------------------------------------------------
 * A checklist on the side, a conversation in the middle. The consultant answers
 * in their own words and the checklist fills in behind them, rather than being
 * marched through eleven form fields.
 *
 * The layout is the point. A wizard that hides its own progress makes people
 * anxious about how long it will take, and a form that shows everything at once
 * makes them close the tab. This shows the whole shape of the task permanently
 * while only ever asking two to four things at a time.
 *
 * Each proposal is a saved session, the way a chat is. It is not filled in one
 * sitting, so it survives a reload, appears in the rail, and is reopened by its
 * own URL. It is kept in its own store rather than in the conversation store
 * because it is not a conversation: it is a document being assembled, with its
 * own lifecycle and its own end.
 */

export function ProposalPage() {
  useDocumentTitle("Build a proposal");

  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  // Which proposal is open. In the URL rather than in state, so it is
  // linkable, survives a reload, and lets the rail highlight the open one
  // with the matcher it already has.
  const activeId = searchParams.get("p");

  // Read once, at mount. Every later change of `activeId` is handled by the
  // effect below, which is the only thing that swaps sessions.
  const opened = React.useMemo(
    () => (activeId ? findProposal(activeId) : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );
  const loadedRef = React.useRef<string | null>(activeId);

  const [state, setState] = React.useState<ProposalState | null>(
    opened?.state ?? null,
  );
  const [transcript, setTranscript] = React.useState<readonly TranscriptEntry[]>(
    opened?.transcript ?? [],
  );
  // Written, deliberately not read. The two flags this page needs are derived
  // from the state instead, because a server snapshot goes stale the moment a
  // consultant skips a slot. Kept because it is the server's own answer and
  // the first thing to compare against when the two disagree.
  const [, setProgress] = React.useState<ProposalProgress | null>(null);
  const [plan, setPlan] = React.useState<ProposalPlan | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  // Slots the consultant has ticked to hand to Vault, and how far through
  // drafting them we are. Ticking is separate from drafting because a
  // consultant reads the whole batch of questions before deciding which ones
  // they cannot answer, and drafting the first one the moment it is ticked
  // takes that decision away mid-thought.
  const [handOver, setHandOver] = React.useState<readonly string[]>([]);
  const [drafting, setDrafting] = React.useState<{
    done: number;
    total: number;
    label: string;
  } | null>(null);

  // The draft checked against itself. Held here rather than saved with the
  // proposal on purpose: a review describes the document as it was at that
  // moment, and a stored one would still be on screen after an edit,
  // describing a document that no longer exists. Cleared whenever the
  // document moves.
  const [selfReview, setSelfReview] = React.useState<ReviewResultData | null>(
    null,
  );
  const [checking, setChecking] = React.useState<{
    history: string[];
    current: string;
    chars: number;
  } | null>(null);

  // Generation is the one stage with visible progress, so it gets its own
  // state rather than sharing `busy`: the page stays readable while a dozen
  // sections arrive one at a time.
  const [writing, setWriting] = React.useState<{
    planned: readonly { section_id: string; title: string }[];
    sections: readonly ProposalSection[];
    active: string | null;
    streaming: string;
  } | null>(null);

  const scrollRef = React.useRef<HTMLDivElement | null>(null);
  const controllerRef = React.useRef<AbortController | null>(null);

  React.useEffect(() => {
    return () => {
      controllerRef.current?.abort();
    };
  }, []);

  /**
   * Open whichever proposal the URL names.
   *
   * Runs when the rail switches proposals or starts a new one. The route does
   * not change, so React keeps this component mounted and nothing would reset
   * on its own; every piece of per-session state is cleared here, in one place,
   * rather than being left to whichever handler navigated.
   */
  React.useEffect(() => {
    if (activeId === loadedRef.current) return;
    loadedRef.current = activeId;

    controllerRef.current?.abort();
    controllerRef.current = null;

    const saved = activeId ? findProposal(activeId) : null;
    setState(saved?.state ?? null);
    setTranscript(saved?.transcript ?? []);
    setProgress(null);
    setPlan(null);
    setWriting(null);
    setHandOver([]);
    setDrafting(null);
    setSelfReview(null);
    setChecking(null);
    setError(null);
    setBusy(false);
  }, [activeId]);

  /**
   * Save after every change.
   *
   * Only ever the session the URL is on. Switching proposals clears the state
   * a render before the new one arrives, and without this guard the outgoing
   * proposal would be written back one last time under the incoming URL.
   */
  React.useEffect(() => {
    if (!state || loadedRef.current !== state.proposal_id) return;

    // Opening a proposal is not working on it. The state and transcript here
    // are the store's own objects until something changes them, so identity is
    // an exact test for "nothing happened yet" and keeps a proposal from
    // jumping to the top of the rail just because it was read.
    const saved = findProposal(state.proposal_id);
    if (saved && saved.state === state && saved.transcript === transcript) return;

    saveProposal(state, transcript);
  }, [state, transcript]);

  /**
   * Take the state the server sent, and claim the URL the first time.
   *
   * A proposal becomes a saved session the moment the server gives it an id,
   * which is what keeps an untouched page out of the rail: an unstarted
   * proposal is the absence of a record rather than an empty one. The claim is
   * made here, at the one point a new id can appear, rather than in the saving
   * effect, so a stale render can never put a closed proposal back in the URL.
   */
  const adopt = React.useCallback(
    (next: ProposalState) => {
      setState(next);
      if (loadedRef.current === next.proposal_id) return;
      loadedRef.current = next.proposal_id;
      setSearchParams({ p: next.proposal_id }, { replace: true });
    },
    [setSearchParams],
  );

  React.useEffect(() => {
    scrollRef.current?.scrollTo({
      top: scrollRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [transcript.length, busy]);

  const activeSlotIds = React.useMemo(
    () => (state?.pending_questions ?? []).map((question) => question.slot_id),
    [state],
  );

  async function send(text: string, files: readonly File[]) {
    if (busy) return;

    // Captured before the turn, because the turn clears the ticks.
    const pending = [...handOver];

    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;

    setBusy(true);
    setError(null);

    if (text.trim() || files.length > 0) {
      setTranscript((current) => [
        ...current,
        {
          id: `u_${String(Date.now())}`,
          author: "user",
          text:
            text.trim() ||
            `Uploaded ${String(files.length)} ${files.length === 1 ? "file" : "files"}.`,
        },
      ]);
    }

    try {
      const result = state
        ? await takeTurn(state, text, controller.signal)
        : await startProposal(files, text, controller.signal);

      adopt(result.state);
      setProgress(result.progress);
      // The plan is a reading of the ledger, and the ledger just changed.
      // Keeping a stale one on screen is worse than showing none.
      setPlan(null);
      setTranscript((current) => [
        ...current,
        {
          id: `v_${String(Date.now())}`,
          author: "vault",
          text: "",
          questions: result.questions,
          // What this turn learned, so a wrong extraction is visible at the
          // moment it happens rather than three turns later in the plan.
          learned: newFacts(state, result.state),
        },
      ]);

      // Anything ticked for Vault is drafted after the answer, not before.
      // The answer is the better source, and a slot the message turned out to
      // answer is dropped from the batch rather than drafted over: a
      // consultant who ticked "deliverables" and then described them has
      // answered it, whatever the tick said a minute ago.
      if (pending.length > 0) {
        const stillOpen = draftableSlotIds(result.state);
        const remaining = pending.filter((slotId) =>
          stillOpen.includes(slotId),
        );

        setHandOver([]);

        if (remaining.length > 0) {
          controllerRef.current = null;
          setBusy(false);
          await draftMany(remaining, result.state);
          return;
        }
      }
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === "AbortError") return;

      if (caught instanceof ProposalError) {
        setError(caught.message);
        // A failed turn costs the turn, not the proposal.
        if (caught.state) adopt(caught.state);
      } else {
        setError("Something went wrong.");
      }
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = null;
        setBusy(false);
      }
    }
  }

  /**
   * Hand the ticked slots to Vault, one after another.
   *
   * Sequential rather than parallel, and deliberately so: each draft returns a
   * new state, and two started from the same one would each write over the
   * other's facts. Sequential also means each result appears as it lands
   * rather than all of them after the last, which matters when a single draft
   * is minutes.
   *
   * One failure does not stop the rest. A slot that could not be drafted stays
   * open, which is the same outcome as never having asked.
   */
  async function draftMany(
    slotIds: readonly string[],
    from?: ProposalState,
  ) {
    const start = from ?? state;
    if (!start || slotIds.length === 0) return;

    const controller = new AbortController();
    controllerRef.current = controller;
    setBusy(true);
    setError(null);
    setPlan(null);

    let working = start;
    const failed: string[] = [];

    for (const [index, slotId] of slotIds.entries()) {
      setDrafting({
        done: index,
        total: slotIds.length,
        label: labelFor(working, slotId),
      });

      try {
        const result = await draftSlot(working, slotId, controller.signal);
        working = result.state;

        adopt(result.state);
        setProgress(result.progress);
        setTranscript((current) => [
          ...current,
          {
            id: `d_${String(Date.now())}_${slotId}`,
            author: "vault",
            text: "",
            draft: result.draft,
          },
        ]);
      } catch (caught) {
        if (caught instanceof DOMException && caught.name === "AbortError") {
          setDrafting(null);
          return;
        }
        failed.push(labelFor(working, slotId));
      }
    }

    if (failed.length > 0) {
      setError(
        `Could not draft ${failed.join(", ")}. ` +
          "Those are still yours to answer; anything else drafted fine.",
      );
    }

    setHandOver([]);
    setDrafting(null);

    if (controllerRef.current === controller) {
      controllerRef.current = null;
      setBusy(false);
    }
  }

  async function openPlan() {
    if (busy || !state) return;

    const controller = new AbortController();
    controllerRef.current = controller;
    setBusy(true);
    setError(null);

    try {
      setPlan(await fetchPlan(state, controller.signal));
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === "AbortError") return;
      setError(
        caught instanceof ProposalError ? caught.message : "Something went wrong.",
      );
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = null;
        setBusy(false);
      }
    }
  }

  /**
   * Record that a slot is skipped, not relevant, or back in play.
   *
   * Local, like confirming: it is a decision a person made in the browser and
   * the state is already theirs. It travels on the next request, and a skipped
   * slot stops blocking the plan and stops being asked about immediately.
   */
  function decide(slotId: string, override: "deferred" | "dismissed" | null) {
    if (!state) return;

    adopt(setSlotOverride(state, slotId, override));
    // Ticking a slot for Vault and then skipping it are contradictory.
    setHandOver((current) => current.filter((item) => item !== slotId));
    setPlan(null);
  }

  /** Mark a drafted value as read. Done locally: the state is already ours. */
  function confirm(factId: string) {
    if (!state) return;
    const next = confirmFact(state, factId);
    adopt(next);
    setPlan((current) =>
      current === null
        ? current
        : {
            ...current,
            unread: current.unread.filter((id) => id !== factId),
            exportable: current.unread.filter((id) => id !== factId).length === 0,
            entries: current.entries.map((entry) => ({
              ...entry,
              facts: entry.facts.map((fact) =>
                fact.fact_id === factId ? { ...fact, confirmed: true } : fact,
              ),
              all_unread:
                entry.all_unread &&
                !entry.facts.some((fact) => fact.fact_id === factId),
            })),
          },
    );
  }

  /**
   * Write the proposal.
   *
   * `only` regenerates a subset after an edit, and that is the case with all
   * the care in it: the sections nobody touched have to survive, in place, in
   * order, while three of twelve are rewritten. So the run is seeded with what
   * is being kept rather than starting empty, and the incoming sections land
   * beside them.
   *
   * `from` is the state to write from, for the caller that has just changed
   * the ledger and cannot wait for a re-render to see its own edit.
   */
  async function generate(
    only?: readonly string[],
    notes?: Readonly<Record<string, string>>,
    from?: ProposalState,
  ) {
    const current = from ?? state;
    if (busy || !current) return;

    const controller = new AbortController();
    controllerRef.current = controller;
    setBusy(true);
    setError(null);
    setPlan(null);
    // The review described the document as it was. It is about to change.
    setSelfReview(null);

    // What this run is not rewriting. Empty for a first generation, which is
    // what makes that case fall out of the same code.
    const existing = writing?.sections ?? written;
    const keep = only
      ? existing.filter((section) => !only.includes(section.section_id))
      : [];
    const knownPlan = only
      ? (writing?.planned ??
          existing.map((section) => ({
            section_id: section.section_id,
            title: section.title,
          })))
      : [];

    setWriting({
      planned: knownPlan,
      sections: keep,
      active: null,
      streaming: "",
    });

    await generateProposal(
      current,
      {
        onPlan(planned) {
          // Merged, not replaced. A partial run plans three sections, and the
          // document still has twelve.
          setWriting((state_) =>
            state_ === null
              ? state_
              : {
                  ...state_,
                  planned: [
                    ...state_.planned,
                    ...planned.filter(
                      (entry) =>
                        !state_.planned.some(
                          (known) => known.section_id === entry.section_id,
                        ),
                    ),
                  ],
                },
          );
        },
        onSectionStart(sectionId) {
          setWriting((current) =>
            current === null
              ? current
              : { ...current, active: sectionId, streaming: "" },
          );
        },
        onToken(_sectionId, text) {
          setWriting((current) =>
            current === null
              ? current
              : { ...current, streaming: current.streaming + text },
          );
        },
        onSection(section) {
          // The checked section replaces the streamed text, which is the same
          // words plus whatever the traceability check found.
          setWriting((current) =>
            current === null
              ? current
              : {
                  ...current,
                  sections: [...current.sections, section],
                  active: null,
                  streaming: "",
                },
          );
        },
        onDone(sections) {
          const whole = [...keep, ...sections];

          setWriting((state_) =>
            state_ === null
              ? state_
              : { ...state_, sections: whole, active: null, streaming: "" },
          );
          // The whole document, not the part that was rewritten, because this
          // row is what a reload reads back and what the export sends.
          setTranscript((entries) => [
            ...entries,
            {
              id: `g_${String(Date.now())}`,
              author: "vault",
              text: "",
              sections: whole,
            },
          ]);
        },
        onError(message) {
          setError(message);
        },
      },
      only,
      controller.signal,
      notes,
    ).catch((caught: unknown) => {
      if (caught instanceof DOMException && caught.name === "AbortError") return;
      setError("Something went wrong while writing.");
    });

    if (controllerRef.current === controller) {
      controllerRef.current = null;
      setBusy(false);
    }
  }

  /**
   * Read an editing instruction. Interprets only; nothing is written.
   *
   * The written section ids go up with it, so the server cannot come back
   * naming a section that does not exist and cannot promise to rewrite one
   * that was never generated.
   */
  async function interpretEdit(instruction: string): Promise<EditOutcome> {
    if (!state) throw new ProposalError("There is nothing to change yet.");

    return editProposal(
      state,
      instruction,
      written.map((section) => section.section_id),
    );
  }

  /** The person agreed. Move the ledger, then rewrite exactly what went stale. */
  async function applyEdit(outcome: EditOutcome) {
    if (outcome.kind === "unclear") return;

    adopt(outcome.state);
    // Both read the ledger, and the ledger just moved.
    setPlan(null);
    setSelfReview(null);

    if (outcome.stale.length === 0) return;

    await generate(
      outcome.stale,
      outcome.kind === "prose" ? { [outcome.sectionId]: outcome.note } : undefined,
      // Passed explicitly: `state` in this closure is the one from before the
      // edit, and writing from it would undo the change that was just agreed.
      outcome.state,
    );
  }

  /**
   * Read the draft the way the reviewer reads a client's document.
   *
   * Pure reuse: the same pipeline, the same readiness verdict clamped against
   * its own severity counts, the same checklist. "Not ready to send" about
   * your own proposal is the signal worth having, and it is worth more from
   * the machinery that says it about everyone else's.
   *
   * The draft goes as plain text rather than as the exported file, so that
   * checking it does not depend on having already confirmed everything in it.
   */
  async function check() {
    if (busy || checking || written.length === 0) return;

    const controller = new AbortController();
    controllerRef.current = controller;

    setSelfReview(null);
    setError(null);
    setChecking({ history: [], current: "Reading the draft", chars: 0 });

    const file = new File([asPlainText(written)], "Proposal draft.txt", {
      type: "text/plain",
    });

    await reviewDocuments(
      [file],
      {
        onStage(_stage, message) {
          setChecking((current) =>
            current === null
              ? current
              : {
                  history: [...current.history, current.current],
                  current: message,
                  chars: current.chars,
                },
          );
        },
        onToken(text) {
          setChecking((current) =>
            current === null
              ? current
              : { ...current, chars: current.chars + text.length },
          );
        },
        onDone(result) {
          setChecking(null);
          setSelfReview(result);
        },
        onError(message) {
          setChecking(null);
          setError(message);
        },
      },
      controller.signal,
    ).catch((caught: unknown) => {
      if (caught instanceof DOMException && caught.name === "AbortError") return;
      setChecking(null);
      setError("The check could not finish.");
    });

    if (controllerRef.current === controller) controllerRef.current = null;
  }

  const started = state !== null;
  // Derived from the state rather than read from `progress`, always.
  //
  // The server sends both, and both are computed from the same rule, but a
  // server value is a snapshot from before the consultant's last decision:
  // skipping a slot changes what is draftable and what is blocking
  // immediately, and a draft restored from storage has no progress at all
  // until the next turn. The server still decides, and refuses anything it
  // disagrees with; this only decides what to show.
  const draftable = state ? draftableSlotIds(state) : [];
  const planReady = state ? isPlanReady(state) : false;
  // From the transcript, not from `writing`, so a proposal written yesterday
  // can be downloaded today without being written again.
  const written = writtenSections(transcript);
  const labels = new Map(
    (state?.slots ?? []).map((slot) => [slot.slot_id, slot.label] as const),
  );

  return (
    <div className="flex h-full min-h-0">
      {/* The rail. Hidden below lg, where it becomes a summary above the
          conversation instead: a 240px column on a phone is not a checklist. */}
      {started ? (
        <aside className="hidden w-64 shrink-0 overflow-y-auto border-r border-border px-4 py-6 lg:block">
          <ProposalChecklist
            state={state}
            activeSlotIds={activeSlotIds}
            onDecide={decide}
            busy={busy}
          />

          {/* Starting another one leaves this one where it is. The rail lists
              it, and it reopens exactly as it was left. */}
          <Button
            variant="ghost"
            size="sm"
            className="mt-6 w-full justify-start text-tertiary hover:text-primary"
            onClick={() => {
              void navigate(NEW_PROPOSAL_PATH);
            }}
          >
            <RotateCcw className="size-3.5" aria-hidden />
            Start a new proposal
          </Button>

          <DeleteProposal
            onDelete={() => {
              deleteProposal(state.proposal_id);
              void navigate(NEW_PROPOSAL_PATH);
            }}
          />
        </aside>
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto flex w-full max-w-composer flex-col gap-6 px-4 py-8 sm:px-6">
            {!started ? <Opening /> : null}

            {started ? (
              <div className="lg:hidden">
                <ProposalChecklist
                  state={state}
                  activeSlotIds={activeSlotIds}
                  onDecide={decide}
                  busy={busy}
                />
              </div>
            ) : null}

            {transcript.map((entry) => (
              <TranscriptRow
                key={entry.id}
                entry={entry}
                draft={entry.draft}
                draftable={draftable}
                selected={handOver}
                onToggle={(slotId) => {
                  setHandOver((current) =>
                    current.includes(slotId)
                      ? current.filter((item) => item !== slotId)
                      : [...current, slotId],
                  );
                }}
                onDraftSelected={() => {
                  void draftMany(handOver);
                }}
                onDecide={decide}
                busy={busy}
              />
            ))}

            {drafting ? (
              <div className="flex items-center gap-2 pl-8 text-caption text-tertiary sm:pl-9">
                <Loader2 className="size-3.5 animate-spin" aria-hidden />
                Drafting {drafting.label} and checking it ({drafting.done + 1}{" "}
                of {drafting.total})
              </div>
            ) : busy ? (
              <Working turn={state?.turn ?? 0} />
            ) : null}

            {error ? (
              <p className="rounded-lg border border-stop-border bg-stop-bg px-3 py-2 text-sm text-primary">
                {error} Your answers are safe, try again.
              </p>
            ) : null}

            {writing ? (
              <ProposalDocument
                planned={writing.planned}
                sections={writing.sections}
                streaming={writing.streaming}
                activeSectionId={writing.active}
              />
            ) : null}

            {checking ? (
              <ReviewProgress
                history={checking.history}
                current={checking.current}
                streamedChars={checking.chars}
              />
            ) : null}

            {selfReview ? (
              <ReviewResult
                review={selfReview}
                storageKey={`proposal:${state?.proposal_id ?? "draft"}`}
              />
            ) : null}

            {/* Offered once there is something to change, and only when the
                page is idle: an edit landing mid-generation would be applied
                to a document that is still moving. */}
            {written.length > 0 && !busy && !checking ? (
              <ProposalEditor
                labels={labels}
                titles={
                  new Map(
                    written.map(
                      (section) => [section.section_id, section.title] as const,
                    ),
                  )
                }
                onInterpret={interpretEdit}
                onApply={applyEdit}
                busy={busy}
              />
            ) : null}

            {plan ? (
              <ProposalPlanView
                plan={plan}
                labels={labels}
                onConfirm={confirm}
                busy={busy}
              />
            ) : null}

            {/* Hidden while a check runs, so a second long job cannot be
                started on top of it. The composer still aborts it, which is
                the one way out a person needs. */}
            {state && !busy && !checking ? (
              <div className="flex flex-wrap gap-2">
                {!plan ? (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="text-tertiary hover:text-primary"
                    onClick={() => {
                      void openPlan();
                    }}
                  >
                    <ClipboardCheck className="size-3.5" aria-hidden />
                    {planReady ? "Review the plan" : "Review what you have so far"}
                  </Button>
                ) : null}

                {/* Offered only once every required answer exists. Writing a
                    proposal with a hole in it produces a document whose hole
                    is invisible in the prose. */}
                {planReady ? (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="text-tertiary hover:text-primary"
                    onClick={() => {
                      void generate();
                    }}
                  >
                    <PenLine className="size-3.5" aria-hidden />
                    {writing ? "Write it again" : "Write the proposal"}
                  </Button>
                ) : null}

                {written.length > 0 ? (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="text-tertiary hover:text-primary"
                    onClick={() => {
                      void check();
                    }}
                  >
                    <ShieldCheck className="size-3.5" aria-hidden />
                    {selfReview ? "Check it again" : "Check it before it goes out"}
                  </Button>
                ) : null}

                {written.length > 0 ? (
                  <ExportActions
                    state={state}
                    sections={written}
                    onError={setError}
                  />
                ) : null}
              </div>
            ) : null}
          </div>
        </div>

        <div className="shrink-0 px-4 pb-4 sm:px-6 sm:pb-6">
          <div className="mx-auto w-full max-w-composer">
            <Composer
              // Wrapped rather than passed directly: `send` is async, and a
              // promise handed to a JSX handler is a floating promise.
              onSend={(text, files) => {
                void send(text, files);
              }}
              busy={busy}
              allowFiles={!started}
              handedOver={handOver.length}
            />
          </div>
        </div>
      </div>
    </div>
  );
}

/**
 * Downloading the finished draft.
 *
 * Two versions of one document. The plain one is what goes to the client. The
 * internal copy adds an appendix saying where every value came from and marks
 * the figures that trace to nothing, which is what somebody reviewing the
 * proposal needs and what must never be the thing that gets sent. It is
 * offered second, and it says what it is.
 *
 * The gate is shown, not hidden. A greyed-out button with no explanation is
 * how a person concludes the software is broken; naming the values and where
 * to confirm them turns it into one more thing to do. The server checks the
 * same condition regardless, because a request can arrive without this page.
 */
function ExportActions({
  state,
  sections,
  onError,
}: {
  state: ProposalState;
  sections: readonly ProposalSection[];
  onError: (message: string | null) => void;
}) {
  const [saving, setSaving] = React.useState<"client" | "internal" | null>(null);
  const unread = unconfirmedFacts(state);

  async function download(annotated: boolean) {
    setSaving(annotated ? "internal" : "client");
    onError(null);

    try {
      const file = await exportProposal(state, sections, { annotated });
      saveFile(file.blob, file.filename);
    } catch (caught) {
      onError(
        caught instanceof ProposalError
          ? caught.message
          : "The file could not be built.",
      );
    } finally {
      setSaving(null);
    }
  }

  if (!canExport(state)) {
    const labels = new Map(
      state.slots.map((slot) => [slot.slot_id, slot.label] as const),
    );
    const named = [
      ...new Set(unread.map((fact) => labels.get(fact.slot_id) ?? fact.slot_id)),
    ];

    return (
      <p className="flex items-center gap-1.5 text-caption text-tertiary">
        <Download className="size-3.5 shrink-0" aria-hidden />
        Before this can be downloaded, read what Vault drafted for{" "}
        {named.join(", ")}. Open the plan to confirm{" "}
        {unread.length === 1 ? "it" : "them"}.
      </p>
    );
  }

  return (
    <>
      <Button
        variant="ghost"
        size="sm"
        disabled={saving !== null}
        className="text-tertiary hover:text-primary"
        onClick={() => {
          void download(false);
        }}
      >
        {saving === "client" ? (
          <Loader2 className="size-3.5 animate-spin" aria-hidden />
        ) : (
          <Download className="size-3.5" aria-hidden />
        )}
        Download as Word
      </Button>

      <Button
        variant="ghost"
        size="sm"
        disabled={saving !== null}
        className="text-tertiary hover:text-primary"
        onClick={() => {
          void download(true);
        }}
      >
        {saving === "internal" ? (
          <Loader2 className="size-3.5 animate-spin" aria-hidden />
        ) : null}
        Internal copy, with sources
      </Button>
    </>
  );
}

/**
 * Deleting a proposal, in two clicks.
 *
 * A saved proposal is days of a consultant's answers and there is no undo, so
 * a single click cannot be the whole gesture. Two clicks in the same place is
 * enough of a pause to catch the wrong one, and self-cancels the moment the
 * mouse leaves.
 */
function DeleteProposal({ onDelete }: { onDelete: () => void }) {
  const [confirming, setConfirming] = React.useState(false);

  if (!confirming) {
    return (
      <Button
        variant="ghost"
        size="sm"
        className="w-full justify-start text-tertiary hover:text-primary"
        onClick={() => {
          setConfirming(true);
        }}
      >
        <Trash2 className="size-3.5" aria-hidden />
        Delete this proposal
      </Button>
    );
  }

  return (
    <div
      className="mt-1 flex flex-col gap-1 rounded-lg border border-stop-border bg-stop-bg px-2.5 py-2"
      onMouseLeave={() => {
        setConfirming(false);
      }}
    >
      <p className="text-caption text-primary">
        Delete this proposal and everything answered in it?
      </p>
      <div className="flex gap-2">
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
    </div>
  );
}

function Opening() {
  return (
    <div className="flex flex-col gap-3 py-8">
      <h1 className="text-h2 text-primary">Build a proposal</h1>
      <p className="text-base text-secondary">
        Start from a client brief, RFP or SOW and Vault will read what it
        already answers, or start from nothing and answer as you go.
      </p>
      <p className="text-sm text-tertiary">
        Nothing is written until the checklist is complete. Every value keeps a
        record of where it came from, and anything a model assumed has to be
        confirmed before the document can leave.
      </p>
    </div>
  );
}

function TranscriptRow({
  entry,
  draft,
  draftable,
  selected,
  onToggle,
  onDraftSelected,
  onDecide,
  busy,
}: {
  entry: TranscriptEntry;
  draft?: DraftOutcome;
  draftable: readonly string[];
  selected: readonly string[];
  onToggle: (slotId: string) => void;
  onDraftSelected: () => void;
  onDecide: (slotId: string, override: "deferred" | "dismissed" | null) => void;
  busy: boolean;
}) {
  if (entry.author === "user") {
    return (
      <div className="flex animate-rise justify-end">
        <div className="max-w-[85%] rounded-2xl rounded-br-md border border-border bg-surface-raised px-4 py-2.5 text-base text-primary shadow-xs">
          {entry.text}
        </div>
      </div>
    );
  }

  const chosen = (entry.questions ?? [])
    .map((question) => question.slot_id)
    .filter((slotId) => selected.includes(slotId));

  return (
    <div className="flex animate-rise gap-3 sm:gap-4">
      <VaultMark size={20} className="mt-1 shrink-0 text-accent" aria-hidden />

      <div className="flex min-w-0 flex-1 flex-col gap-3">
        {entry.learned && entry.learned.length > 0 ? (
          <Learned facts={entry.learned} />
        ) : null}

        {draft ? <DraftOutcomeView draft={draft} /> : null}

        {entry.sections && entry.sections.length > 0 ? (
          <ProposalDocument
            planned={entry.sections.map((section) => ({
              section_id: section.section_id,
              title: section.title,
            }))}
            sections={entry.sections}
            streaming=""
            activeSectionId={null}
          />
        ) : null}

        {entry.questions && entry.questions.length > 0 ? (
          <ul className="flex flex-col gap-2.5">
            {entry.questions.map((question) => (
              <li key={question.slot_id} className="flex flex-col gap-1">
                <span className="text-base text-primary">{question.text}</span>

                {/* A toggle rather than an action. Offered only against
                    slots the server says are draftable: asked, unanswered,
                    and not a fact about the client Vault has no way to know. */}
                {draftable.includes(question.slot_id) ? (
                  <button
                    type="button"
                    role="checkbox"
                    aria-checked={selected.includes(question.slot_id)}
                    disabled={busy}
                    onClick={() => {
                      onToggle(question.slot_id);
                    }}
                    className={cn(
                      "flex items-center gap-2 self-start rounded-md px-2 py-1 text-caption transition-colors",
                      selected.includes(question.slot_id)
                        ? "bg-surface-selected text-primary"
                        : "text-tertiary hover:text-secondary",
                      busy && "opacity-50",
                    )}
                  >
                    <span
                      className={cn(
                        "flex size-3.5 shrink-0 items-center justify-center rounded border transition-colors",
                        selected.includes(question.slot_id)
                          ? "border-brand-400 bg-brand-400 text-on-brand"
                          : "border-border-strong",
                      )}
                    >
                      {selected.includes(question.slot_id) ? (
                        <Check className="size-2.5" aria-hidden />
                      ) : null}
                    </span>
                    <Sparkles className="size-3" aria-hidden />
                    I do not have one, you propose something
                  </button>
                ) : null}

                {/* The third option, and the one that was missing. Some
                    questions are not yours to answer: a price a partner sets,
                    a decision nobody has taken yet. Skipping stops it
                    blocking the plan and stops it being asked again, and it
                    stays visible in the checklist so it is not forgotten. */}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    onDecide(question.slot_id, "deferred");
                  }}
                  className={cn(
                    "self-start px-2 py-0.5 text-caption text-tertiary transition-colors hover:text-secondary",
                    busy && "opacity-50",
                  )}
                >
                  Skip this for now
                </button>
              </li>
            ))}
          </ul>
        ) : draft ? null : (
          <p className="text-base text-secondary">
            Nothing further to ask right now.
          </p>
        )}

        {/* One confirm for the whole batch. Ticking is a decision about which
            questions the consultant cannot answer, and it is made across all
            of them at once, not one at a time. */}
        {chosen.length > 0 ? (
          <div className="flex flex-wrap items-center gap-3">
            <Button
              size="sm"
              disabled={busy}
              onClick={onDraftSelected}
            >
              <Sparkles className="size-3.5" aria-hidden />
              Draft {chosen.length}{" "}
              {chosen.length === 1 ? "answer" : "answers"}
            </Button>
            <span className="text-caption text-tertiary">
              Each one is checked against the Vault and the web before it
              lands, so this takes a few minutes.
            </span>
          </div>
        ) : null}
      </div>
    </div>
  );
}

/**
 * What the turn just recorded.
 *
 * Shown at the moment it happens rather than saved for the plan screen. An
 * extraction from a client's RFP is wrong sometimes, and a silently wrong
 * client name propagates into every section of the finished document.
 */
function Learned({ facts }: { facts: readonly ProposalFact[] }) {
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-surface-inset px-3 py-2">
      <span className="eyebrow text-tertiary">Recorded</span>
      {facts.map((fact) => (
        <div key={fact.fact_id} className="flex items-baseline gap-2">
          <span className="text-sm text-secondary">{fact.value}</span>
          {fact.commitment ? (
            <span className="shrink-0 font-mono text-[10px] text-warn">
              binding
            </span>
          ) : null}
        </div>
      ))}
    </div>
  );
}

function Working({ turn }: { turn: number }) {
  return (
    <div className="flex items-center gap-2 pl-8 text-caption text-tertiary sm:pl-9">
      <Loader2 className="size-3.5 animate-spin" aria-hidden />
      {turn === 0 ? "Reading the brief" : "Working out what to ask next"}
    </div>
  );
}

function Composer({
  onSend,
  busy,
  allowFiles,
  handedOver,
}: {
  onSend: (text: string, files: readonly File[]) => void;
  busy: boolean;
  /** Only before the first turn. The brief is read once and then dropped. */
  allowFiles: boolean;
  /** How many questions are ticked for Vault, so sending can say so. */
  handedOver: number;
}) {
  const [value, setValue] = React.useState("");
  const [files, setFiles] = React.useState<File[]>([]);
  const inputRef = React.useRef<HTMLInputElement | null>(null);

  const canSend = !busy && (value.trim().length > 0 || files.length > 0);

  function submit() {
    if (!canSend) return;
    onSend(value.trim(), files);
    setValue("");
    setFiles([]);
  }

  return (
    <div className="flex flex-col gap-2">
      {/* Answering some and handing over others is one submit, not two. The
          answer runs first because it is the better source, and a question the
          answer turns out to cover is dropped from the hand-over rather than
          drafted over. */}
      {handedOver > 0 ? (
        <p className="px-2 text-caption text-tertiary">
          {handedOver} {handedOver === 1 ? "question is" : "questions are"}{" "}
          ticked for Vault. Answer the rest here and send, and{" "}
          {handedOver === 1 ? "it is" : "they are"} drafted straight after.
        </p>
      ) : null}

      {files.length > 0 ? (
        <div className="flex flex-wrap gap-1.5">
          {files.map((file) => (
            <span
              key={`${file.name}-${String(file.size)}`}
              className="flex items-center gap-1.5 rounded-full border border-border bg-surface-raised px-2.5 py-1 text-caption text-secondary"
            >
              {file.name}
              <span data-numeric className="font-mono text-[10px] text-tertiary">
                {formatBytes(file.size)}
              </span>
              <button
                type="button"
                aria-label={`Remove ${file.name}`}
                onClick={() => {
                  setFiles((current) => current.filter((item) => item !== file));
                }}
                className="text-tertiary hover:text-primary"
              >
                <X className="size-3" aria-hidden />
              </button>
            </span>
          ))}
        </div>
      ) : null}

      <div
        className={cn(
          "flex items-end gap-2 rounded-2xl border border-border bg-surface-raised px-2 py-2",
          "focus-within:border-brand-400",
        )}
      >
        {allowFiles ? (
          <>
            <input
              ref={inputRef}
              type="file"
              multiple
              className="hidden"
              accept=".pdf,.docx,.txt,.csv,.xlsx,.zip"
              onChange={(event) => {
                setFiles([...(event.target.files ?? [])]);
                event.target.value = "";
              }}
            />
            <Button
              variant="ghost"
              size="icon"
              aria-label="Attach a brief"
              className="shrink-0 text-tertiary hover:text-primary"
              onClick={() => inputRef.current?.click()}
            >
              <FileUp className="size-4" aria-hidden />
            </Button>
          </>
        ) : null}

        <Textarea
          value={value}
          onChange={(event) => {
            setValue(event.target.value);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              submit();
            }
          }}
          rows={1}
          placeholder={
            allowFiles
              ? "Attach a brief, or describe the engagement"
              : "Answer in your own words"
          }
          className="min-h-9 resize-none border-0 bg-transparent px-1 py-1.5 shadow-none focus-visible:ring-0"
        />

        <Button
          size="icon"
          aria-label="Send"
          disabled={!canSend}
          onClick={submit}
          className="shrink-0"
        >
          <ArrowUp className="size-4" aria-hidden />
        </Button>
      </div>

      <p className="text-center text-caption text-tertiary">
        Enter to send, Shift and Enter for a new line
      </p>
    </div>
  );
}

/** A slot's human label, for progress text. */
function labelFor(state: ProposalState, slotId: string): string {
  return (
    state.slots.find((slot) => slot.slot_id === slotId)?.label ?? slotId
  );
}

/** The facts this turn added, by difference. */
function newFacts(
  before: ProposalState | null,
  after: ProposalState,
): ProposalFact[] {
  const known = new Set((before?.facts ?? []).map((fact) => fact.fact_id));
  return after.facts.filter((fact) => !known.has(fact.fact_id));
}
