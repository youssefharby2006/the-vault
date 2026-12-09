import { VaultMark } from "@/assets/brand/VaultMark";

/**
 * The Vault | Chat empty state
 * -----------------------------------------------------------------------------
 * Shown until the first message exists. Deliberately almost nothing: a faded
 * mark, one line, and a lot of space.
 *
 * The mark is faded rather than full strength because at this size and at full
 * opacity it competes with the composer, which is the only thing the person
 * needs to find. Fading it keeps the brand present without making it the
 * instruction.
 */
export function ChatEmptyState() {
  return (
    <div className="flex h-full flex-col items-center justify-center px-6 py-16 text-center">
      <div className="animate-rise flex flex-col items-center">
        {/* Faded lockup. Opacity on a wrapper rather than on the glyph, so the
            mark and the wordmark fade together and stay in balance. */}
        <div
          aria-hidden
          className="flex flex-col items-center opacity-[0.22] select-none"
        >
          <VaultMark size={64} className="text-accent" />
          <span className="mt-4 flex flex-col items-center">
            <span className="eyebrow text-[10px]">The</span>
            <span className="text-primary text-display leading-none font-bold tracking-tighter">
              Vault
            </span>
          </span>
        </div>

        <p className="text-secondary mt-10 max-w-sm text-lg">
          Ask in your own words. Get clear answers with sources.
        </p>
      </div>
    </div>
  );
}
