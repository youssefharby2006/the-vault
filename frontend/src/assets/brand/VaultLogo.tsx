/**
 * The Vault | Lockups
 * -----------------------------------------------------------------------------
 * Two lockups only, so the brand cannot drift:
 *   - horizontal, mark plus wordmark, for the sidebar and topbar
 *   - stacked, for login and empty states
 *
 * The wordmark sets "The" in mono at eyebrow scale above "Vault" in the sans
 * display weight. That contrast is the deck's own device (mono labels against
 * a tight sans headline) carried into the product.
 */

import { cn } from "@/lib/utils";
import { VaultMark, VaultMarkPlate } from "./VaultMark";

export function VaultLogo({
  className,
  showTagline = false,
}: {
  className?: string;
  showTagline?: boolean;
}) {
  return (
    <span className={cn("flex items-center gap-2.5", className)}>
      <VaultMarkPlate size={28} />
      <span className="flex flex-col leading-none">
        <span className="eyebrow text-[9px] leading-none">The</span>
        <span className="text-primary mt-0.5 text-[15px] leading-none font-semibold tracking-tight">
          Vault
        </span>
      </span>
      {showTagline ? (
        <span className="text-tertiary hidden border-l border-border pl-2.5 text-caption sm:inline">
          Institutional knowledge
        </span>
      ) : null}
    </span>
  );
}

export function VaultLogoStacked({ className }: { className?: string }) {
  return (
    <span className={cn("flex flex-col items-center gap-4", className)}>
      <VaultMark size={48} className="text-accent" animated />
      <span className="flex flex-col items-center">
        <span className="eyebrow">The</span>
        <span className="text-primary text-display leading-none font-bold tracking-tighter">
          Vault
        </span>
      </span>
    </span>
  );
}
