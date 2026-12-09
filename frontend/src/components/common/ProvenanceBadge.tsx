/**
 * The Vault | Provenance badge
 * -----------------------------------------------------------------------------
 * The most important component in the design system.
 *
 * A requirement, not a preference: an externally sourced answer must be
 * visually distinct from an internal one, and an abstention must read as a
 * deliberate outcome rather than a failure. This component is the single place
 * that mapping is expressed, so it cannot be applied inconsistently across
 * pages built by different people.
 *
 * Copy rules baked in here on purpose:
 *   - "From internal knowledge" states the source, not the confidence
 *   - "From the public web" is plain and unhedged, so nobody misreads it
 *   - "No reliable answer" does not apologise and does not blame the corpus
 *   - "Sources disagree" surfaces conflict instead of resolving it silently
 */

import { Globe, Lock, ShieldQuestion, Split } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn, formatConfidence } from "@/lib/utils";
import type { ProvenanceState } from "@/types/domain";

const PROVENANCE = {
  internal: {
    tone: "internal" as const,
    icon: Lock,
    label: "From internal knowledge",
    short: "Internal",
    explain: "Grounded in documents from this company's own index.",
  },
  external: {
    tone: "external" as const,
    icon: Globe,
    label: "From the public web",
    short: "External",
    explain:
      "Internal knowledge did not cover this. The question was cleaned of client detail before searching.",
  },
  withheld: {
    tone: "withheld" as const,
    icon: ShieldQuestion,
    label: "No reliable answer",
    short: "Withheld",
    explain:
      "Neither internal nor public sources supported an answer, so none was given.",
  },
  contested: {
    tone: "contested" as const,
    icon: Split,
    label: "Sources disagree",
    short: "Contested",
    explain: "Two sources conflict. Both are cited so you can judge.",
  },
} as const;

interface ProvenanceBadgeProps {
  state: ProvenanceState;
  /** 0 to 1. Shown in the tooltip only, never as the headline. */
  confidence?: number;
  /** `short` for dense rows, `full` for the answer header. */
  length?: "short" | "full";
  className?: string;
}

export function ProvenanceBadge({
  state,
  confidence,
  length = "full",
  className,
}: ProvenanceBadgeProps) {
  const config = PROVENANCE[state];
  const Icon = config.icon;

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Badge tone={config.tone} className={cn("cursor-help", className)}>
          <Icon />
          {length === "short" ? config.short : config.label}
        </Badge>
      </TooltipTrigger>
      <TooltipContent>
        <span className="block">{config.explain}</span>
        {confidence !== undefined ? (
          <span className="text-tertiary mt-1 block font-mono text-[10px]">
            retrieval confidence {formatConfidence(confidence)}
          </span>
        ) : null}
      </TooltipContent>
    </Tooltip>
  );
}

export { PROVENANCE };
