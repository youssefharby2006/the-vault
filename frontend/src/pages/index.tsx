/**
 * The Vault | Pages
 * -----------------------------------------------------------------------------
 * Route-level components. Each is a placeholder for now, on purpose: this
 * increment delivers the foundation, and building pages here would grow scope
 * past the boundary that was agreed.
 *
 * Each entry names the requirement it will serve so the next increment starts
 * from intent rather than from a blank file.
 */

import { PagePlaceholder } from "./PagePlaceholder";

export { ProposalPage } from "./ProposalPage";

export function HistoryPage() {
  return (
    <PagePlaceholder
      eyebrow="Ask"
      title="History"
      description="Questions you have asked, with the answer and routing decision kept alongside each one."
      requirement="per-query logging, FR-27 to FR-28"
    />
  );
}

export function ReportsPage() {
  return (
    <PagePlaceholder
      eyebrow="Ask"
      title="Report to tasks"
      description="Upload a report, review the tasks it suggests, then export the ones you confirm."
      requirement="report upload and task extraction, FR-17 to FR-21"
    />
  );
}

export function SourcesPage() {
  return (
    <PagePlaceholder
      eyebrow="Knowledge"
      title="Sources"
      description="What is connected, when each source was last checked, and what changed."
      requirement="freshness and lifecycle, FR-22 to FR-25"
    />
  );
}

export function DocumentsPage() {
  return (
    <PagePlaceholder
      eyebrow="Knowledge"
      title="Documents"
      description="Everything in the index, with its freshness state and chunk count."
      requirement="the document inventory, FR-22"
    />
  );
}

export function DocumentDetailPage() {
  return (
    <PagePlaceholder
      eyebrow="Knowledge"
      title="Document"
      description="One document, the chunks drawn from it, and the answers that have cited it."
      requirement="citation resolution, FR-5"
    />
  );
}

export function GapsPage() {
  return (
    <PagePlaceholder
      eyebrow="Knowledge"
      title="Content gaps"
      description="Questions that fell through to the public web or returned nothing, which is the list of what to ingest next."
      requirement="content-gap reporting, P1"
    />
  );
}

export function ActivityPage() {
  return (
    <PagePlaceholder
      eyebrow="Operate"
      title="Activity"
      description="Routing decisions, confidence, answer origin, citation counts and per-stage timings."
      requirement="observability, FR-27 to FR-30"
    />
  );
}

export function TrustPage() {
  return (
    <PagePlaceholder
      eyebrow="Operate"
      title="Trust checks"
      description="Citation validity, abstention accuracy, external labelling and the leak gate."
      requirement="the success metrics in the PRD"
    />
  );
}

export function SettingsPage() {
  return (
    <PagePlaceholder
      eyebrow="Operate"
      title="Settings"
      description="Appearance, motion, keyboard shortcuts and your account."
      requirement="appearance and account preferences"
    />
  );
}

export { AskPage } from "./AskPage";
export { AboutPage } from "./AboutPage";
export { PagePlaceholder } from "./PagePlaceholder";
export { NotFoundPage } from "./NotFoundPage";
export { DesignSystemPage } from "./DesignSystemPage";
