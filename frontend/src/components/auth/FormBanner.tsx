/**
 * The Vault | Form-level message
 * -----------------------------------------------------------------------------
 * For the things that are not about one field: a wrong password, a rate limit,
 * a link that has expired, or a confirmation that something was sent.
 *
 * `role` is chosen from the tone rather than fixed. An error is an alert and
 * interrupts a screen reader; a confirmation is a status and waits its turn.
 * Using alert for both is how a form becomes exhausting to use without sight.
 */

import { AlertTriangle, CheckCircle2, Info } from "lucide-react";

import { cn } from "@/lib/utils";

type Tone = "error" | "success" | "info";

const TONES: Record<Tone, { className: string; icon: typeof Info }> = {
  error: {
    className: "border-stop-border bg-stop-bg text-stop",
    icon: AlertTriangle,
  },
  success: { className: "border-ok-border bg-ok-bg text-ok", icon: CheckCircle2 },
  info: { className: "border-info-border bg-info-bg text-info", icon: Info },
};

export function FormBanner({
  tone = "error",
  children,
  className,
}: {
  tone?: Tone;
  children: React.ReactNode;
  className?: string;
}) {
  const { className: toneClass, icon: Icon } = TONES[tone];

  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={cn(
        "flex items-start gap-2.5 rounded-md border px-3 py-2.5",
        toneClass,
        className,
      )}
    >
      <Icon className="mt-px size-4 shrink-0" />
      <span className="text-sm leading-snug">{children}</span>
    </div>
  );
}
