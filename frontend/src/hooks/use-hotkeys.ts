import * as React from "react";

type Handler = (event: KeyboardEvent) => void;

interface HotkeyOptions {
  /** Fire even when focus is in an input. Off by default, so typing is safe. */
  readonly enableInFormFields?: boolean;
  readonly enabled?: boolean;
}

function isFormField(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return (
    target.isContentEditable ||
    ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)
  );
}

/**
 * Binds a keyboard shortcut. Accepts "mod+k", "shift+?", "escape".
 * `mod` maps to Cmd on Apple platforms and Ctrl elsewhere.
 */
export function useHotkey(
  combo: string,
  handler: Handler,
  options: HotkeyOptions = {},
) {
  const { enableInFormFields = false, enabled = true } = options;
  const handlerRef = React.useRef(handler);
  handlerRef.current = handler;

  React.useEffect(() => {
    if (!enabled) return;

    const parts = combo.toLowerCase().split("+");
    const key = parts[parts.length - 1];
    const needsMod = parts.includes("mod");
    const needsShift = parts.includes("shift");
    const needsAlt = parts.includes("alt");

    function onKeyDown(event: KeyboardEvent) {
      if (!enableInFormFields && isFormField(event.target)) return;

      const mod = event.metaKey || event.ctrlKey;
      if (needsMod !== mod) return;
      if (needsShift !== event.shiftKey) return;
      if (needsAlt !== event.altKey) return;
      if (event.key.toLowerCase() !== key) return;

      event.preventDefault();
      handlerRef.current(event);
    }

    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [combo, enableInFormFields, enabled]);
}
