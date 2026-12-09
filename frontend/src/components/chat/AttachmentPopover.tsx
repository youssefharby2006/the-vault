import * as React from "react";

import { AlertTriangle, FolderOpen, Loader2, Paperclip } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  FILE_ACCEPT_ATTRIBUTE,
  MAX_FILE_LABEL,
  SUPPORTED_FORMATS,
  validateFile,
} from "@/components/upload/upload-config";
import { uploadDocument, UploadError, type UploadedDocument } from "@/lib/api";
import { cn } from "@/lib/utils";

/**
 * The Vault | Attachment popup
 * -----------------------------------------------------------------------------
 * Picks one file, sends it to `/api/upload`, and hands the parsed document to
 * the composer. The file is parsed for this conversation only: the server
 * keeps no copy and nothing is written to the index (FR-19).
 *
 * The formats and the size limit are shown before the file picker rather than
 * after a rejection, because finding out a format is unsupported by having an
 * upload fail is the worst version of this interaction.
 *
 * The limits come from the upload page's config rather than a second list
 * here. That list used to include Markdown, which the server's parser has
 * never accepted, so the popup was advertising a format that could only fail.
 */

interface AttachmentPopoverProps {
  onAttach: (document: UploadedDocument) => void;
  /**
   * Raw files, kept alongside the parsed document.
   *
   * /review takes the files themselves in one multipart request, so it needs
   * the File objects, not the parsed text /ask sends back with each question.
   * Both are reported and the composer uses whichever the command needs.
   */
  onFiles?: (files: File[]) => void;
  /** Allows several files at once, which /review needs and /ask does not. */
  multiple?: boolean;
  /** Blocks attaching while an answer is streaming. */
  disabled?: boolean;
}

export function AttachmentPopover({
  onAttach,
  onFiles,
  multiple = false,
  disabled = false,
}: AttachmentPopoverProps) {
  const [open, setOpen] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const inputRef = React.useRef<HTMLInputElement | null>(null);
  // Survives the component being closed mid-upload, so a slow parse cannot
  // call setState after the popover has gone.
  const abortRef = React.useRef<AbortController | null>(null);

  React.useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  async function handleFiles(files: File[]) {
    const refused = files
      .map((file) => ({ file, refusal: validateFile(file) }))
      .filter((entry) => entry.refusal !== null);

    if (refused.length > 0) {
      setError(
        refused
          .map((entry) => `${entry.file.name}: ${entry.refusal ?? ""}`)
          .join("  "),
      );
      return;
    }

    if (onFiles) {
      // Handed over whole. The server parses them as part of the review, so
      // there is nothing to upload separately.
      onFiles(files);
      setOpen(false);
      return;
    }

    const file = files[0];
    if (!file) return;

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setBusy(true);
    setError(null);

    try {
      const parsed = await uploadDocument(file, controller.signal);
      if (controller.signal.aborted) return;
      onAttach(parsed);
      setOpen(false);
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === "AbortError") return;
      setError(
        caught instanceof UploadError
          ? caught.message
          : "The file could not be attached.",
      );
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) setError(null);
      }}
    >
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Attach a file"
          disabled={disabled}
          className={cn(
            "text-tertiary shrink-0 transition-colors",
            open && "bg-surface-active text-primary",
          )}
        >
          <Paperclip />
        </Button>
      </PopoverTrigger>

      <PopoverContent side="top" align="start" className="w-72">
        <div className="flex flex-col gap-3">
          <div className="flex flex-col gap-1">
            <span className="text-primary text-sm font-medium">
              Attach a file
            </span>
            <span className="text-tertiary text-caption">
              Up to {MAX_FILE_LABEL} per file
            </span>
          </div>

          <Button
            variant="secondary"
            size="sm"
            className="w-full"
            disabled={busy}
            onClick={() => inputRef.current?.click()}
          >
            {busy ? <Loader2 className="animate-spin" /> : <FolderOpen />}
            {busy ? "Reading file" : "Browse files"}
          </Button>

          {error ? (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-warn-border bg-surface-inset px-2 py-1.5"
            >
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warn" />
              <span className="text-caption text-secondary">{error}</span>
            </div>
          ) : null}

          <div className="flex flex-col gap-2">
            <span className="eyebrow">Supported formats</span>
            <ul className="flex flex-wrap gap-1.5">
              {SUPPORTED_FORMATS.map((format) => (
                <li
                  key={format}
                  className={cn(
                    "rounded-sm border border-border bg-surface-inset px-1.5 py-0.5",
                    "font-mono text-[10px] font-medium tracking-wide text-tertiary",
                  )}
                >
                  {format}
                </li>
              ))}
            </ul>
          </div>
        </div>

        {/* Single by default: the planner prompt carries one document, so
            accepting several for a question would silently drop all but one.
            /review opts in, because comparing documents is the point. */}
        <input
          ref={inputRef}
          type="file"
          multiple={multiple}
          accept={FILE_ACCEPT_ATTRIBUTE}
          className="sr-only"
          tabIndex={-1}
          aria-hidden
          onChange={(event) => {
            const picked = Array.from(event.target.files ?? []);
            // Cleared so re-picking the same file after an error still fires.
            event.target.value = "";
            if (picked.length > 0) void handleFiles(picked);
          }}
        />
      </PopoverContent>
    </Popover>
  );
}
