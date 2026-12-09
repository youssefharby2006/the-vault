/**
 * The Vault | Design system reference
 * -----------------------------------------------------------------------------
 * A working page, not documentation. It renders the real tokens and the real
 * components, so a drift between what is written down and what ships is
 * visible immediately rather than at review.
 *
 * Route: /design. Not in the sidebar. It is a developer surface.
 */

import * as React from "react";

import {
  BORDER_TOKENS,
  BRAND_STEPS,
  PROVENANCE_TOKENS,
  STATUS_TOKENS,
  SURFACE_TOKENS,
  TEXT_TOKENS,
  TYPE_SCALE,
  type TypeScaleKey,
} from "@/design/tokens";
import {
  EmptyState,
  Kbd,
  MetricTile,
  ProvenanceBadge,
  Surface,
  ThinkingIndicator,
  ErrorState,
} from "@/components/common";
import { PageContainer, PageHeader } from "@/components/layout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { useDocumentTitle } from "@/hooks";
import { APP } from "@/lib/config";
import type { ProvenanceState } from "@/types/domain";
import { Inbox, Plus } from "lucide-react";

export function DesignSystemPage() {
  useDocumentTitle("Design system");

  return (
    <PageContainer width="wide">
      <PageHeader
        eyebrow={`${APP.name} · ${APP.version}`}
        title="Design system"
        description="Every token and primitive, rendered live. If something here looks wrong, the token is wrong, not the page."
      />

      <div className="flex flex-col gap-12 pb-20">
        <Section
          title="Colour"
          note="Semantic names only. Feature code never reaches for a raw step."
        >
          <SwatchRow
            label="Brand"
            swatches={BRAND_STEPS.map((step) => ({
              name: String(step),
              cssVar: `--brand-${String(step)}`,
            }))}
          />
          <SwatchRow
            label="Surface"
            swatches={SURFACE_TOKENS.map((v) => ({
              name: v.replace("--", ""),
              cssVar: v,
            }))}
          />
          <SwatchRow
            label="Border"
            swatches={BORDER_TOKENS.map((v) => ({
              name: v.replace("--", ""),
              cssVar: v,
            }))}
          />
          <SwatchRow
            label="Text"
            swatches={TEXT_TOKENS.map((v) => ({
              name: v.replace("--text-", ""),
              cssVar: v,
            }))}
          />
        </Section>

        <Section
          title="Provenance"
          note="The load-bearing distinction in this product. An external answer must never be mistaken for an internal one."
        >
          <div className="flex flex-wrap gap-2">
            {PROVENANCE_TOKENS.map((state) => (
              <ProvenanceBadge
                key={state}
                state={state as ProvenanceState}
                confidence={0.72}
              />
            ))}
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Surface className="surface-internal p-4">
              <span className="eyebrow text-internal">Internal answer</span>
              <p className="mt-2 text-sm text-secondary">
                Grounded in the company index, with citations that resolve to a
                document and heading.
              </p>
            </Surface>
            <Surface className="surface-external p-4">
              <span className="eyebrow text-external">External answer</span>
              <p className="mt-2 text-sm text-secondary">
                Fetched from the public web after the question was cleaned.
                Different wash, different border, at a glance.
              </p>
            </Surface>
          </div>
        </Section>

        <Section
          title="Typography"
          note="Inter for the interface, JetBrains Mono for every machine truth: labels, ids, scores, timings."
        >
          <div className="flex flex-col gap-4">
            {(Object.keys(TYPE_SCALE) as TypeScaleKey[]).map((key) => (
              <div
                key={key}
                className="flex flex-col gap-1 border-b border-border-subtle pb-4 last:border-0 sm:flex-row sm:items-baseline sm:gap-6"
              >
                <span className="eyebrow w-28 shrink-0">{key}</span>
                <span className={TYPE_SCALE[key].cls}>
                  Grounded, cited, on premise
                </span>
                <span className="ml-auto shrink-0 text-caption text-tertiary">
                  {TYPE_SCALE[key].role}
                </span>
              </div>
            ))}
          </div>
        </Section>

        <Section
          title="Buttons"
          note="One primary action per surface. Never two."
        >
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary">
              <Plus />
              Ask a question
            </Button>
            <Button variant="secondary">Secondary</Button>
            <Button variant="outline">Outline</Button>
            <Button variant="ghost">Ghost</Button>
            <Button variant="danger">Remove source</Button>
            <Button variant="link">Open document</Button>
            <Button disabled>Disabled</Button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {(["xs", "sm", "md", "lg"] as const).map((size) => (
              <Button key={size} size={size} variant="secondary">
                {size}
              </Button>
            ))}
          </div>
        </Section>

        <Section title="Status and badges">
          <div className="flex flex-wrap gap-2">
            <Badge tone="neutral">Neutral</Badge>
            <Badge tone="accent">Accent</Badge>
            {STATUS_TOKENS.map((tone) => (
              <Badge key={tone} tone={tone}>
                {tone}
              </Badge>
            ))}
            <Badge tone="ok" size="sm">
              indexed
            </Badge>
            <Badge tone="warn" size="sm">
              changed
            </Badge>
          </div>
        </Section>

        <Section
          title="Metrics"
          note="Tabular figures, and the threshold beside the number rather than in a legend."
        >
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <MetricTile
              label="recall@10"
              value="0.87"
              target="target >= 0.85"
              status="ok"
            />
            <MetricTile
              label="citation validity"
              value="0.93"
              target="target >= 0.95"
              status="warn"
            />
            <MetricTile
              label="leak rate"
              value="0"
              target="hard gate = 0"
              status="ok"
            />
            <MetricTile
              label="p95 latency"
              value="11.4s"
              target="target < 15s"
              status="ok"
            />
          </div>
        </Section>

        <Section title="Inputs and keys">
          <div className="grid max-w-md gap-3">
            <Input placeholder="Search documents" />
            <Input placeholder="Invalid value" aria-invalid />
            <Input placeholder="Disabled" disabled />
          </div>
          <div className="flex items-center gap-2 text-sm text-tertiary">
            Open search with <Kbd>⌘K</Kbd> and toggle the rail with <Kbd>⌘B</Kbd>
          </div>
        </Section>

        <Section title="Feedback states">
          <ThinkingIndicator />
          <div className="grid gap-3 sm:grid-cols-2">
            <Surface className="p-0">
              <EmptyState
                icon={Inbox}
                title="No documents yet"
                description="Connect a source to start building the index."
                action={
                  <Button variant="primary" size="sm">
                    Connect a source
                  </Button>
                }
              />
            </Surface>
            <ErrorState
              detail="fetch failed: connection refused"
              onRetry={() => undefined}
            />
          </div>
          <div className="flex flex-col gap-2">
            <Skeleton className="h-4 w-2/3" />
            <Skeleton className="h-4 w-full" />
            <Skeleton className="h-4 w-4/5" />
          </div>
        </Section>

        <Section title="Elevation">
          <div className="grid gap-3 sm:grid-cols-4">
            {(["flat", "raised", "overlay", "inset"] as const).map(
              (elevation) => (
                <Surface key={elevation} elevation={elevation} className="p-4">
                  <span className="eyebrow">{elevation}</span>
                </Surface>
              ),
            )}
          </div>
        </Section>
      </div>
    </PageContainer>
  );
}

function Section({
  title,
  note,
  children,
}: {
  title: string;
  note?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h3 className="text-h3 text-primary">{title}</h3>
        {note ? <p className="max-w-2xl text-sm text-tertiary">{note}</p> : null}
      </div>
      <Separator />
      <div className="flex flex-col gap-4 pt-1">{children}</div>
    </section>
  );
}

function SwatchRow({
  label,
  swatches,
}: {
  label: string;
  swatches: { name: string; cssVar: string }[];
}) {
  return (
    <div className="flex flex-col gap-2">
      <span className="eyebrow">{label}</span>
      <div className="flex flex-wrap gap-2">
        {swatches.map(({ name, cssVar }) => (
          <div key={cssVar} className="flex w-20 flex-col gap-1.5">
            <div
              className="h-12 rounded-md border border-border"
              style={{ backgroundColor: `var(${cssVar})` }}
            />
            <span className="truncate font-mono text-[10px] text-tertiary">
              {name}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
