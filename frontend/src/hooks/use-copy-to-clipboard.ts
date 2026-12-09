import * as React from "react";

/**
 * Copy with a short confirmation window. Citations get copied constantly during
 * a client call, so the affordance needs to confirm without a toast.
 */
export function useCopyToClipboard(resetAfterMs = 1600) {
  const [copied, setCopied] = React.useState(false);
  const timer = React.useRef<number | undefined>(undefined);

  React.useEffect(
    () => () => {
      window.clearTimeout(timer.current);
    },
    [],
  );

  const copy = React.useCallback(
    async (value: string) => {
      try {
        await navigator.clipboard.writeText(value);
        setCopied(true);
        window.clearTimeout(timer.current);
        timer.current = window.setTimeout(() => {
          setCopied(false);
        }, resetAfterMs);
        return true;
      } catch {
        setCopied(false);
        return false;
      }
    },
    [resetAfterMs],
  );

  return { copied, copy } as const;
}
