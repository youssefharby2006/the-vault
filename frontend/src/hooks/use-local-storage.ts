import * as React from "react";

/**
 * Persisted state. Tolerates a missing, corrupt or unavailable store rather
 * than throwing: private browsing and locked-down enterprise profiles both
 * make localStorage unreliable, and losing a preference must never break a
 * render.
 */
export function useLocalStorage<T>(
  key: string,
  initialValue: T,
): [T, (value: T | ((prev: T) => T)) => void] {
  const read = React.useCallback((): T => {
    if (typeof window === "undefined") return initialValue;
    try {
      const raw = window.localStorage.getItem(key);
      return raw === null ? initialValue : (JSON.parse(raw) as T);
    } catch {
      return initialValue;
    }
  }, [key, initialValue]);

  const [stored, setStored] = React.useState<T>(read);

  const setValue = React.useCallback(
    (value: T | ((prev: T) => T)) => {
      setStored((prev) => {
        const next =
          typeof value === "function" ? (value as (p: T) => T)(prev) : value;
        try {
          window.localStorage.setItem(key, JSON.stringify(next));
        } catch {
          // Preference is not persisted. The session still works.
        }
        return next;
      });
    },
    [key],
  );

  // Keep tabs in step. Two windows open on one Mac mini is the normal case.
  React.useEffect(() => {
    function onStorage(event: StorageEvent) {
      if (event.key === key) setStored(read());
    }
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener("storage", onStorage);
    };
  }, [key, read]);

  return [stored, setValue];
}
