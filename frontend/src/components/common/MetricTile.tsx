/**
 * The Vault | Metric tile
 * -----------------------------------------------------------------------------
 * For the numbers this project is actually judged on: recall, citation
 * validity, abstention accuracy, p95 latency, leak count.
 *
 * The value is set in mono with tabular figures so a column of tiles aligns,
 * and the target sits beside the value rather than in a legend, because a
 * number without its threshold is not information.
 */

import { cn } from "@/lib/utils";

type MetricStatus = "ok" | "warn" | "stop" | "neutral";

const STATUS_TEXT: Record<MetricStatus, string> = {
  ok: "text-ok",
  warn: "text-warn",
  stop: "text-stop",
  neutral: "text-primary",
};

interface MetricTileProps {
  label: string;
  value: string;
  /** The threshold this is measured against, e.g. "target >= 0.85". */
  target?: string;
  status?: MetricStatus;
  className?: string;
}

export function MetricTile({
  label,
  value,
  target,
  status = "neutral",
  className,
}: MetricTileProps) {
  return (
    <div
      className={cn(
        "flex flex-col gap-1.5 rounded-lg border border-border bg-surface-raised p-4",
        className,
      )}
    >
      <span className="eyebrow">{label}</span>
      <span
        data-numeric
        className={cn(
          "font-mono text-h2 leading-none font-semibold tracking-tight",
          STATUS_TEXT[status],
        )}
      >
        {value}
      </span>
      {target ? (
        <span className="text-tertiary font-mono text-[10px]">{target}</span>
      ) : null}
    </div>
  );
}
