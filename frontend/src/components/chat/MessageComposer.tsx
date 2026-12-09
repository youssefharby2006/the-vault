import * as React from "react";

import { ArrowUp, FileText, PenLine, Plus, ScanSearch, Square, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { formatBytes } from "@/components/upload/upload-config";
import type { UploadedDocument } from "@/lib/api";
import {
  EMPTY_COMMAND_VALUES,
  PROPOSAL_COMMAND,
  REVIEW_COMMAND,
  buildCommandText,
  commandFromDraft,
  hasQuestion,
  modeFromDraft,
  suggestMenu,
  type Command,
  type CommandFieldKey,
  type CommandValues,
  type MenuEntry,
} from "@/lib/commands";
import { cn } from "@/lib/utils";

import { AttachmentPopover } from "./AttachmentPopover";

/**
 * The Vault | Message composer
 * -----------------------------------------------------------------------------
 * Three regions on one row: attach on the left, the input in the middle, send
 * on the right. The row grows with the text rather than scrolling inside a
 * fixed box, so a long question stays readable while it is being written.
 *
 * The whole surface carries the focus ring rather than the textarea alone. The
 * person's mental model is that they clicked into a box, so the box should be
 * what lights up, and a ring around the bare textarea inside a bordered
 * container reads as two nested fields.
 *
 * Two modes. Free text is the ordinary question. Typing a slash offers the
 * commands, and naming one turns the composer into that command's form: a chip
 * with the command, one field per optional reference, and one field per
 * question, each with its placeholder greyed in until it is filled. The form
 * assembles the same text a person could have typed by hand, so the backend
 * sees one grammar whichever way the command arrived.
 *
 * Typing "/review-document" (or the older "/review") switches the composer into
 * review mode. That is a different request to a different endpoint over
 * different input - several raw files rather than one parsed document - so the
 * change is made visible rather than left as a hidden prefix: the placeholder,
 * the attachment behaviour and the send button all change with it.
 *
 * "/build-proposal" is typed here and run elsewhere. The proposal builder is a
 * page rather than a message, because it has a checklist alongside the
 * conversation and a lifecycle that outlives one exchange.
 *
 * Both are offered in the slash menu beside the form commands. Picking one
 * types its name, which is all it takes to switch.
 */

export interface ComposerSubmission {
  readonly mode: "ask" | "review" | "proposal";
  /** The text with the command prefix removed. Empty is valid for a review. */
  readonly text: string;
  /** Set in ask mode when a document is attached. */
  readonly document?: UploadedDocument;
  /** Set in review mode. The files go to the server as they are. */
  readonly files?: readonly File[];
}

interface MessageComposerProps {
  onSend: (submission: ComposerSubmission) => void;
  /** True while a reply is pending. Blocks a second send. */
  busy?: boolean;
  /** Ends the run in progress. Absent means it cannot be stopped. */
  onStop?: () => void;
}

export function MessageComposer({
  onSend,
  busy = false,
  onStop,
}: MessageComposerProps) {
  const [value, setValue] = React.useState("");
  const [attached, setAttached] = React.useState<UploadedDocument | null>(null);
  const [files, setFiles] = React.useState<File[]>([]);

  // Set once a mode command is typed, including while it is the only word.
  const mode = busy ? undefined : modeFromDraft(value);
  const reviewMode = mode?.name === REVIEW_COMMAND;
  const proposalMode = mode?.name === PROPOSAL_COMMAND;

  const [command, setCommand] = React.useState<Command | null>(null);
  const [values, setValues] = React.useState<CommandValues>(EMPTY_COMMAND_VALUES);

  const [menuIndex, setMenuIndex] = React.useState(0);
  // Escape closes the menu until the draft changes again, so a person who
  // wants to type "/api" as a plain question can.
  const [menuDismissed, setMenuDismissed] = React.useState(false);

  const draftRef = React.useRef<HTMLTextAreaElement | null>(null);
  const firstQuestionRef = React.useRef<HTMLTextAreaElement | null>(null);

  const suggestions = command || menuDismissed ? [] : suggestMenu(value);
  const menuOpen = suggestions.length > 0;
  const highlighted = suggestions[Math.min(menuIndex, suggestions.length - 1)];

  // A review is about the documents, not the sentence, so files alone are
  // enough to send. A question needs words. The proposal command needs neither:
  // it is a jump to a different surface.
  const canSend =
    !busy &&
    (command
      ? hasQuestion(values)
      : proposalMode
        ? true
        : reviewMode
          ? files.length > 0
          : value.trim().length > 0);

  function enterCommand(next: Command, rest = "") {
    setCommand(next);
    setValues({ ...EMPTY_COMMAND_VALUES, questions: [rest] });
    setValue("");
    setMenuDismissed(false);
    setMenuIndex(0);
    // After the form has rendered. The first question is where typing
    // continues, whichever field the command has in front of it.
    window.setTimeout(() => firstQuestionRef.current?.focus(), 0);
  }

  function leaveCommand() {
    setCommand(null);
    setValues(EMPTY_COMMAND_VALUES);
    window.setTimeout(() => draftRef.current?.focus(), 0);
  }

  /** A menu pick. A form command opens its form; a mode command is typed in,
   *  because its name is what switches the composer. */
  function pick(entry: MenuEntry) {
    if (entry.kind === "form") {
      enterCommand(entry.command);
      return;
    }
    setValue(`${entry.command.name} `);
    setMenuDismissed(false);
    setMenuIndex(0);
    window.setTimeout(() => draftRef.current?.focus(), 0);
  }

  function submit() {
    if (!canSend) return;
    // The attachment deliberately outlives the message. Asking three questions
    // about one document is the normal case, and clearing it on send would
    // make the second question silently lose the document it refers to.
    if (command) {
      onSend({
        mode: "ask",
        text: buildCommandText(command, values),
        document: attached ?? undefined,
      });
      setCommand(null);
      setValues(EMPTY_COMMAND_VALUES);
      return;
    }
    if (proposalMode) {
      onSend({
        mode: "proposal",
        text: mode.rest,
      });
      setValue("");
      return;
    }
    if (reviewMode) {
      onSend({
        mode: "review",
        text: mode.rest,
        files,
      });
      setValue("");
      setFiles([]);
      return;
    }
    onSend({
      mode: "ask",
      text: value.trim(),
      document: attached ?? undefined,
    });
    setValue("");
  }

  function handleDraftChange(next: string) {
    setValue(next);
    setMenuDismissed(false);
    setMenuIndex(0);
    const named = commandFromDraft(next);
    if (named) enterCommand(named.command, named.rest);
  }

  function handleDraftKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (menuOpen) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        setMenuIndex((index) => (index + 1) % suggestions.length);
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        setMenuIndex(
          (index) => (index - 1 + suggestions.length) % suggestions.length,
        );
        return;
      }
      if ((event.key === "Enter" || event.key === "Tab") && highlighted) {
        event.preventDefault();
        pick(highlighted);
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        setMenuDismissed(true);
        return;
      }
    }

    // Enter sends, Shift+Enter opens a line. IME composition is excluded, or
    // selecting a candidate with Enter would send a half-typed question.
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      submit();
    }
  }

  function setField(key: CommandFieldKey, next: string) {
    setValues((current) => ({ ...current, [key]: next }));
  }

  function setQuestion(index: number, next: string) {
    setValues((current) => ({
      ...current,
      questions: current.questions.map((question, position) =>
        position === index ? next : question,
      ),
    }));
  }

  function addQuestion() {
    setValues((current) => ({
      ...current,
      questions: [...current.questions, ""],
    }));
  }

  function removeQuestion(index: number) {
    setValues((current) => ({
      ...current,
      questions:
        current.questions.length > 1
          ? current.questions.filter((_, position) => position !== index)
          : current.questions,
    }));
  }

  function handleFormKeyDown(event: React.KeyboardEvent<HTMLElement>) {
    if (event.key === "Escape") {
      event.preventDefault();
      leaveCommand();
    }
  }

  function handleReferenceKeyDown(event: React.KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter") {
      event.preventDefault();
      firstQuestionRef.current?.focus();
    }
  }

  function handleQuestionKeyDown(
    event: React.KeyboardEvent<HTMLTextAreaElement>,
  ) {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      submit();
    }
  }

  return (
    <div className="flex flex-col gap-2">
      {reviewMode ? (
        <ReviewModeBanner
          files={files}
          onRemove={(index) => {
            setFiles((current) => current.filter((_, i) => i !== index));
          }}
        />
      ) : attached ? (
        <AttachedFile
          document={attached}
          onRemove={() => {
            setAttached(null);
          }}
        />
      ) : null}

      <div className="relative">
        {menuOpen ? (
          <CommandMenu
            suggestions={suggestions}
            highlightedIndex={menuIndex}
            onHighlight={setMenuIndex}
            onPick={pick}
          />
        ) : null}

        <div
          className={cn(
            "flex items-end gap-1.5 rounded-2xl border border-border",
            "bg-surface-raised px-2 py-2 shadow-lg",
            "transition-[border-color,box-shadow] duration-[180ms] ease-standard",
            "focus-within:border-accent-border focus-within:shadow-glow",
            reviewMode && "border-accent-border",
          )}
        >
          <AttachmentPopover
            onAttach={setAttached}
            {...(reviewMode
              ? {
                  multiple: true,
                  onFiles: (picked: File[]) => {
                    setFiles((current) => [...current, ...picked]);
                  },
                }
              : {})}
            disabled={busy}
          />

          {command ? (
            <CommandForm
              command={command}
              values={values}
              firstQuestionRef={firstQuestionRef}
              onLeave={leaveCommand}
              onField={setField}
              onQuestion={setQuestion}
              onAddQuestion={addQuestion}
              onRemoveQuestion={removeQuestion}
              onKeyDown={handleFormKeyDown}
              onReferenceKeyDown={handleReferenceKeyDown}
              onQuestionKeyDown={handleQuestionKeyDown}
            />
          ) : (
            <>
              <label className="sr-only" htmlFor="composer">
                {reviewMode ? "Review documents" : "Ask a question"}
              </label>
              <Textarea
                id="composer"
                ref={draftRef}
                value={value}
                onChange={(event) => {
                  handleDraftChange(event.target.value);
                }}
                onKeyDown={handleDraftKeyDown}
                placeholder={
                  proposalMode
                    ? "Press send to open the proposal builder"
                    : reviewMode
                      ? "Attach the documents to review"
                      : "Ask a question, or type / for commands"
                }
                maxHeight={200}
                className="flex-1 px-1 py-1.5"
                role="combobox"
                aria-expanded={menuOpen}
                aria-controls={menuOpen ? "command-menu" : undefined}
                aria-activedescendant={
                  menuOpen ? `command-option-${String(menuIndex)}` : undefined
                }
                aria-autocomplete="list"
              />
            </>
          )}

          {/* While something is running, the same button ends it.
              A disabled composer with no way out is only defensible if there
              is one, and this is the place a person already looks. */}
          {busy && onStop ? (
            <Button
              variant="primary"
              size="icon-sm"
              onClick={onStop}
              aria-label="Stop"
              className="rounded-lg"
            >
              <Square className="fill-current" />
            </Button>
          ) : (
            <Button
              variant="primary"
              size="icon-sm"
              onClick={submit}
              disabled={!canSend}
              aria-label={
                proposalMode
                  ? "Open the proposal builder"
                  : reviewMode
                    ? "Start the review"
                    : "Send question"
              }
              className="rounded-lg"
            >
              {reviewMode ? <ScanSearch /> : proposalMode ? <PenLine /> : <ArrowUp />}
            </Button>
          )}
        </div>
      </div>

      <p className="px-2 text-center text-caption text-disabled">
        {command
          ? "Enter to send. Task and attachment are optional, the question is not. Escape to go back."
          : proposalMode
            ? "The proposal builder has its own page, with a checklist beside the conversation"
            : reviewMode
              ? "Reviewing checks the documents against each other and against what the Vault knows"
              : busy && onStop
                ? "Stop to end the request; what the server kept is shown"
                : "Enter to send, Shift and Enter for a new line. Type / for commands."}
      </p>
    </div>
  );
}

/**
 * The command picker, above the input while a name is being typed.
 *
 * Mouse down rather than click, so picking with the pointer does not first
 * blur the textarea and close the menu it is picking from.
 */
function CommandMenu({
  suggestions,
  highlightedIndex,
  onHighlight,
  onPick,
}: {
  suggestions: readonly MenuEntry[];
  highlightedIndex: number;
  onHighlight: (index: number) => void;
  onPick: (entry: MenuEntry) => void;
}) {
  return (
    <ul
      id="command-menu"
      role="listbox"
      aria-label="Commands"
      className={cn(
        "absolute bottom-full left-0 right-0 z-10 mb-2 animate-rise",
        "rounded-xl border border-border bg-surface-raised p-1 shadow-lg",
      )}
    >
      {suggestions.map((suggestion, index) => (
        <li
          key={suggestion.command.name}
          id={`command-option-${String(index)}`}
          role="option"
          aria-selected={index === highlightedIndex}
          className={cn(
            "flex cursor-pointer flex-wrap items-baseline gap-x-3 gap-y-0.5",
            "rounded-lg px-3 py-2",
            index === highlightedIndex ? "bg-accent-subtle" : "hover:bg-surface-inset",
          )}
          onMouseDown={(event) => {
            event.preventDefault();
            onPick(suggestion);
          }}
          onMouseEnter={() => {
            onHighlight(index);
          }}
        >
          <span className="font-mono text-sm text-accent-text">
            {suggestion.command.name}
          </span>
          <span className="text-caption text-tertiary">
            {suggestion.command.description}
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * The command's form: the chip, the optional references, the questions.
 *
 * Every field shows what it is for in grey until it holds something, and the
 * two kinds are laid out differently on purpose: references are short and
 * sit in a row, questions are sentences and stack, numbered the way the
 * answers will be.
 */
function CommandForm({
  command,
  values,
  firstQuestionRef,
  onLeave,
  onField,
  onQuestion,
  onAddQuestion,
  onRemoveQuestion,
  onKeyDown,
  onReferenceKeyDown,
  onQuestionKeyDown,
}: {
  command: Command;
  values: CommandValues;
  firstQuestionRef: React.RefObject<HTMLTextAreaElement | null>;
  onLeave: () => void;
  onField: (key: CommandFieldKey, value: string) => void;
  onQuestion: (index: number, value: string) => void;
  onAddQuestion: () => void;
  onRemoveQuestion: (index: number) => void;
  onKeyDown: (event: React.KeyboardEvent<HTMLElement>) => void;
  onReferenceKeyDown: (event: React.KeyboardEvent<HTMLInputElement>) => void;
  onQuestionKeyDown: (event: React.KeyboardEvent<HTMLTextAreaElement>) => void;
}) {
  const several = values.questions.length > 1;

  return (
    <div
      className="flex min-w-0 flex-1 flex-col gap-2 px-1 py-1"
      onKeyDown={onKeyDown}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="accent" size="md" className="gap-1 pr-1 font-mono">
          {command.name}
          <button
            type="button"
            onClick={onLeave}
            aria-label={`Leave ${command.name}`}
            className="rounded-sm p-0.5 text-accent-text transition-opacity hover:opacity-70"
          >
            <X className="size-3" />
          </button>
        </Badge>

        {command.fields.map((field) => (
          <Input
            key={field.key}
            size="sm"
            value={values[field.key]}
            onChange={(event) => {
              onField(field.key, event.target.value);
            }}
            onKeyDown={onReferenceKeyDown}
            placeholder={field.placeholder}
            aria-label={field.label}
            spellCheck={false}
            className="min-w-[12rem] flex-1 font-mono text-sm"
          />
        ))}
      </div>

      <div className="flex flex-col gap-1">
        {values.questions.map((question, index) => (
          <div key={index} className="flex items-start gap-1.5">
            {several ? (
              <span
                data-numeric
                className="mt-2 w-5 shrink-0 text-right font-mono text-caption text-tertiary"
              >
                {index + 1}.
              </span>
            ) : null}
            <Textarea
              ref={index === 0 ? firstQuestionRef : undefined}
              value={question}
              onChange={(event) => {
                onQuestion(index, event.target.value);
              }}
              onKeyDown={onQuestionKeyDown}
              placeholder={index === 0 ? "Question" : "Another question"}
              aria-label={`Question ${String(index + 1)}`}
              maxHeight={120}
              className="flex-1 px-1 py-1.5 text-base"
            />
            {several ? (
              <Button
                variant="ghost"
                size="icon-sm"
                onClick={() => {
                  onRemoveQuestion(index);
                }}
                aria-label={`Remove question ${String(index + 1)}`}
                className="size-7 shrink-0 text-tertiary hover:text-primary"
              >
                <X />
              </Button>
            ) : null}
          </div>
        ))}

        <Button
          variant="ghost"
          size="xs"
          onClick={onAddQuestion}
          className="self-start text-tertiary hover:text-primary"
        >
          <Plus />
          Add another question
        </Button>
      </div>
    </div>
  );
}

/**
 * Review mode, with the files queued for it.
 *
 * Shown as a distinct state rather than reusing the single-file chip: the
 * request being composed is a different one, and a person who typed the command
 * by accident should be able to see that immediately.
 */
function ReviewModeBanner({
  files,
  onRemove,
}: {
  files: readonly File[];
  onRemove: (index: number) => void;
}) {
  return (
    <div className="flex animate-rise flex-col gap-2 rounded-xl border border-accent-border bg-accent-subtle px-3 py-2.5">
      <div className="flex items-center gap-2">
        <ScanSearch className="size-3.5 shrink-0 text-accent-text" aria-hidden />
        <span className="eyebrow text-accent-text">Review mode</span>
        <span className="text-caption text-tertiary">
          {files.length === 0
            ? "Attach one or more documents"
            : `${String(files.length)} ${files.length === 1 ? "document" : "documents"}`}
        </span>
      </div>

      {files.length > 0 ? (
        <ul className="flex flex-wrap gap-1.5">
          {files.map((file, index) => (
            <li
              key={`${file.name}-${String(index)}`}
              className="flex items-center gap-2 rounded-lg border border-border bg-surface-raised px-2 py-1"
            >
              <FileText className="size-3 shrink-0 text-tertiary" aria-hidden />
              <span className="max-w-[14rem] truncate text-sm text-primary">
                {file.name}
              </span>
              <span
                data-numeric
                className="shrink-0 font-mono text-[10px] text-tertiary"
              >
                {formatBytes(file.size)}
              </span>
              <Button
                variant="ghost"
                size="icon-sm"
                onClick={() => {
                  onRemove(index);
                }}
                aria-label={`Remove ${file.name}`}
                className="size-5 shrink-0 text-tertiary hover:text-primary"
              >
                <X />
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/**
 * The attached document, shown above the input until it is removed.
 *
 * It sits outside the input row rather than inside it so a long filename
 * cannot squeeze the textarea, and so it stays visible while typing: the
 * person needs to know the next question still carries the document.
 *
 * The note beside it exists because the sticky behaviour is the surprising
 * half. Keeping the file across questions is what people want when they are
 * still discussing it, and the wrong thing the moment they move on, so the
 * chip has to say which of the two it is currently doing.
 */
function AttachedFile({
  document,
  onRemove,
}: {
  document: UploadedDocument;
  onRemove: () => void;
}) {
  return (
    <div className="flex animate-rise flex-wrap items-center gap-x-3 gap-y-1.5">
      {/* max-w-full lets the chip shrink to the composer on a narrow screen.
          Without it the fixed filename cap pushes the remove button off the
          edge of a phone, where nothing scrolls sideways to reach it. */}
      <div
        className={cn(
          "flex min-w-0 max-w-full items-center gap-2.5 rounded-lg",
          "border border-accent-border bg-accent-subtle px-2.5 py-1.5",
        )}
      >
        <FileText className="size-3.5 shrink-0 text-accent-text" />
        <span className="min-w-0 max-w-[22rem] truncate text-sm text-primary">
          {document.name}
        </span>
        <span
          data-numeric
          className="shrink-0 font-mono text-[11px] text-tertiary"
        >
          {formatBytes(document.size)}
        </span>
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={onRemove}
          aria-label={`Remove ${document.name}`}
          className="size-5 shrink-0 text-tertiary hover:text-primary"
        >
          <X />
        </Button>
      </div>

      <p className="text-caption text-tertiary">
        Sent with every question until you remove it.
      </p>
    </div>
  );
}
