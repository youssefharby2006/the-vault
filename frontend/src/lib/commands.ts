/**
 * The Vault | Slash commands
 * -----------------------------------------------------------------------------
 * The browser's copy of `backend/src/orchestration/commands.py`, together with
 * the request shape in `orchestration/local_request.py` and
 * `attachments/request.py`. The backend is the authority: it parses the text
 * this file assembles and refuses what it cannot place. This copy exists so
 * the composer can offer the fields before any text exists.
 *
 * One shape for every form command: an optional task link or id, an optional
 * attachment link (only `/attachment` takes one), then one question or a list
 * of them, answered one by one on a single source list.
 *
 * Two more commands are modes rather than forms, and never reach `/api/ask`:
 * `/review-document` turns the composer into a file drop for a review, and
 * `/build-proposal` opens the proposal builder. They share the slash menu with
 * the form commands so a person finds everything in one place.
 */

export type CommandName = "/comments" | "/clickup" | "/notion" | "/docs" | "/attachment";

export type CommandFieldKey = "task" | "attachment";

export interface CommandField {
  key: CommandFieldKey;
  label: string;
  placeholder: string;
}

export interface Command {
  name: CommandName;
  /** One line under the name in the menu. */
  description: string;
  fields: readonly CommandField[];
}

const TASK: CommandField = {
  key: "task",
  label: "Task",
  placeholder: "Task link or id, optional",
};

const ATTACHMENT: CommandField = {
  key: "attachment",
  label: "Attachment",
  placeholder: "Attachment link, optional",
};

/** A Notion page travels in the same slot a ClickUp task does: the backend
 *  tells the two apart by the shape of the id, and `/comments` takes either. */
const PAGE: CommandField = {
  key: "task",
  label: "Page",
  placeholder: "Notion page link, optional",
};

const TASK_OR_PAGE: CommandField = {
  key: "task",
  label: "Task or page",
  placeholder: "ClickUp task or Notion page link, optional",
};

export const COMMANDS: readonly Command[] = [
  {
    name: "/docs",
    description: "Find documentation across Notion and ClickUp",
    fields: [TASK_OR_PAGE],
  },
  {
    name: "/comments",
    description: "What was said on a task or page, from its comments",
    fields: [TASK_OR_PAGE],
  },
  {
    name: "/clickup",
    description: "Task descriptions and the reports uploaded to them",
    fields: [TASK],
  },
  {
    name: "/notion",
    description: "Notion pages and the files uploaded to them",
    fields: [PAGE],
  },
  {
    name: "/attachment",
    description: "A document a task links to, opened and read on request",
    fields: [TASK, ATTACHMENT],
  },
];

/** Older or plural names the backend also accepts, shown as the command they mean. */
const ALIASES: Readonly<Record<string, CommandName>> = {
  "/work": "/comments",
  "/attachments": "/attachment",
};

export function findCommand(word: string): Command | undefined {
  const lowered = word.toLowerCase();
  const name = ALIASES[lowered] ?? lowered;
  return COMMANDS.find((command) => command.name === name);
}

export interface NamedCommand {
  command: Command;
  /** Whatever followed the name, which becomes the first question. */
  rest: string;
}

/**
 * The command a draft has just named: the name alone, or the name followed by
 * whitespace and anything else. Undefined while the name is still being typed
 * or when the draft is an ordinary question that happens to start with "/".
 */
export function commandFromDraft(draft: string): NamedCommand | undefined {
  const match = /^(\/[a-z]+)(?:\s+([\s\S]*))?$/i.exec(draft.trimStart());
  if (!match) return undefined;
  const command = findCommand(match[1] ?? "");
  if (!command) return undefined;
  return { command, rest: (match[2] ?? "").trim() };
}

/* ---------------------------------------------------------- mode commands */

export type ModeCommandName = "/review-document" | "/build-proposal";

export interface ModeCommand {
  name: ModeCommandName;
  /** One line under the name in the menu. */
  description: string;
}

export const REVIEW_COMMAND: ModeCommandName = "/review-document";
export const PROPOSAL_COMMAND: ModeCommandName = "/build-proposal";

export const MODE_COMMANDS: readonly ModeCommand[] = [
  {
    name: REVIEW_COMMAND,
    description: "Review documents against each other and against what the Vault knows",
  },
  {
    name: PROPOSAL_COMMAND,
    description: "Build a proposal from a brief, or from scratch, on its own page",
  },
];

/** Every spelling that switches a mode. "/review" was the review's name until
 *  2026-09-15 and still works, so nobody's habit breaks. */
const MODE_SPELLINGS: Readonly<Record<string, ModeCommandName>> = {
  "/review-document": REVIEW_COMMAND,
  "/review": REVIEW_COMMAND,
  "/build-proposal": PROPOSAL_COMMAND,
};

export interface NamedMode {
  name: ModeCommandName;
  /** Whatever followed the name. */
  rest: string;
}

/**
 * The mode a draft has switched on: its name alone, or the name followed by
 * whitespace and anything else. Undefined for everything else.
 */
export function modeFromDraft(draft: string): NamedMode | undefined {
  const match = /^(\/[a-z-]+)(?:\s+([\s\S]*))?$/i.exec(draft.trimStart());
  if (!match) return undefined;
  const name = MODE_SPELLINGS[(match[1] ?? "").toLowerCase()];
  if (!name) return undefined;
  return { name, rest: (match[2] ?? "").trim() };
}

/* ------------------------------------------------------------------ menu */

/** One row of the slash menu. A form opens fields; a mode switches the composer. */
export type MenuEntry =
  | { readonly kind: "form"; readonly command: Command }
  | { readonly kind: "mode"; readonly command: ModeCommand };

/**
 * Everything whose name begins with what has been typed after the slash.
 *
 * A mode command already typed in full is left out: its name has done the
 * switching, and a menu still offering it would make Enter pick it again
 * instead of sending.
 */
export function suggestMenu(draft: string): MenuEntry[] {
  const match = /^\/([a-z-]*)$/i.exec(draft.trimStart());
  if (!match) return [];
  const typed = (match[1] ?? "").toLowerCase();
  const offers = (name: string) => name.slice(1).startsWith(typed);

  return [
    ...COMMANDS.filter((command) => offers(command.name)).map(
      (command): MenuEntry => ({ kind: "form", command }),
    ),
    ...MODE_COMMANDS.filter(
      (command) => offers(command.name) && command.name.slice(1) !== typed,
    ).map((command): MenuEntry => ({ kind: "mode", command })),
  ];
}

/* ---------------------------------------------------------------- values */

export interface CommandValues {
  task: string;
  attachment: string;
  questions: readonly string[];
}

export const EMPTY_COMMAND_VALUES: CommandValues = {
  task: "",
  attachment: "",
  questions: [""],
};

export function hasQuestion(values: CommandValues): boolean {
  return values.questions.some((question) => question.trim().length > 0);
}

/**
 * The text the backend parses. The questions always travel as a JSON list,
 * one question or several: inside the brackets a question is taken verbatim,
 * so a link or an id-shaped word inside it cannot be mistaken for a reference.
 */
export function buildCommandText(command: Command, values: CommandValues): string {
  const parts: string[] = [command.name];

  const task = values.task.trim();
  if (task) parts.push(task);

  const attachment = values.attachment.trim();
  if (attachment && command.fields.some((field) => field.key === "attachment")) {
    parts.push(attachment);
  }

  const questions = values.questions
    .map((question) => question.trim())
    .filter((question) => question.length > 0);
  parts.push(JSON.stringify(questions));

  return parts.join(" ");
}
