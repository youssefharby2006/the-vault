/**
 * The Vault | Upload configuration and mock knowledge
 * -----------------------------------------------------------------------------
 * Constants, validation and fake history in one place, so the page holds
 * behaviour and this holds facts. When ingestion becomes real, the limits move
 * to the server and MOCK_KNOWLEDGE_HISTORY is deleted; nothing else changes.
 *
 * The limits are duplicated here rather than shared with the chat composer's
 * attachment popup on purpose: that popup also lists Markdown, this page does
 * not, and quietly unifying them would have changed what the chat page says.
 */

export const SUPPORTED_FORMATS = ["PDF", "DOCX", "XLSX", "TXT", "CSV"] as const;

// The reviewer also accepts a ZIP, which is a container rather than a
// format: the server expands it and parses what is inside.
const SUPPORTED_EXTENSIONS = [
  ".pdf",
  ".docx",
  ".xlsx",
  ".txt",
  ".csv",
  ".zip",
] as const;

/**
 * Passed to the file input so the native picker filters for us. Both extensions
 * and MIME types, because MIME alone misses files with the wrong or missing
 * type on Windows, and extensions alone are ignored by some pickers.
 */
export const FILE_ACCEPT_ATTRIBUTE = [
  ...SUPPORTED_EXTENSIONS,
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "text/plain",
  "text/csv",
  "application/zip",
].join(",");

export const MAX_FILE_BYTES = 25 * 1024 * 1024;
export const MAX_FILE_LABEL = "25 MB";

/* ----------------------------------------------------------- validation */

export interface RejectedFile {
  readonly name: string;
  readonly reason: string;
}

/**
 * Returns why a file cannot be accepted, or null when it can.
 *
 * Extension rather than MIME type, deliberately: browsers report `.csv` as
 * text/csv, application/vnd.ms-excel or an empty string depending on the
 * platform and what is installed, so trusting the reported type rejects valid
 * files on some machines. The server will have to check content properly
 * regardless, which makes this a courtesy check, not a security one.
 */
export function validateFile(file: File): string | null {
  const name = file.name.toLowerCase();
  const accepted = SUPPORTED_EXTENSIONS.some((ext) => name.endsWith(ext));

  if (!accepted) {
    return `unsupported file type. Accepts ${SUPPORTED_FORMATS.join(", ")}.`;
  }
  if (file.size > MAX_FILE_BYTES) {
    return `larger than ${MAX_FILE_LABEL} (${formatBytes(file.size)}).`;
  }
  return null;
}

/* ------------------------------------------------------------ formatting */

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${String(bytes)} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${String(Math.round(kb))} KB`;
  return `${(kb / 1024).toFixed(1)} MB`;
}

/** Fixed locale so the column reads the same on every machine. */
const DATE_FORMAT = new Intl.DateTimeFormat("en-GB", {
  day: "2-digit",
  month: "short",
  year: "numeric",
});

export function formatUploadDate(iso: string): string {
  const parsed = new Date(iso);
  return Number.isNaN(parsed.getTime()) ? "Unknown" : DATE_FORMAT.format(parsed);
}

/* --------------------------------------------------------- knowledge rows */

export type KnowledgeStatus = "indexed" | "processing" | "failed";

export interface KnowledgeRecord {
  readonly id: string;
  readonly name: string;
  /** ISO string. */
  readonly uploadedAt: string;
  readonly status: KnowledgeStatus;
}

/**
 * Fake history. Names are the documents this consultancy would actually
 * ingest, because a truncation or wrapping bug in the table only shows up
 * against realistic length. Two failures are included on purpose: a history
 * table that only ever shows success hides how the failure state looks.
 */
export const MOCK_KNOWLEDGE_HISTORY: readonly KnowledgeRecord[] = [
  {
    id: "k1",
    name: "HubSpot Lifecycle Stage Standard v3.pdf",
    uploadedAt: "2026-07-27T14:20:00.000Z",
    status: "indexed",
  },
  {
    id: "k2",
    name: "Q3 Data Hygiene Audit - Northwind.csv",
    uploadedAt: "2026-07-26T09:05:00.000Z",
    status: "processing",
  },
  {
    id: "k3",
    name: "Pipeline Migration Runbook.docx",
    uploadedAt: "2026-07-24T16:48:00.000Z",
    status: "indexed",
  },
  {
    id: "k4",
    name: "Salesforce Field Mapping (draft).docx",
    uploadedAt: "2026-07-22T11:32:00.000Z",
    status: "failed",
  },
  {
    id: "k5",
    name: "Workflow Naming Conventions.txt",
    uploadedAt: "2026-07-21T08:15:00.000Z",
    status: "indexed",
  },
  {
    id: "k6",
    name: "Client Onboarding Checklist.pdf",
    uploadedAt: "2026-07-17T13:00:00.000Z",
    status: "indexed",
  },
  {
    id: "k7",
    name: "Deal Stage Probability Matrix.csv",
    uploadedAt: "2026-07-15T10:41:00.000Z",
    status: "failed",
  },
  {
    id: "k8",
    name: "Marketing Email Suppression Policy.pdf",
    uploadedAt: "2026-07-09T15:27:00.000Z",
    status: "indexed",
  },
];
