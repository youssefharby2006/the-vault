import * as React from "react";

import { token } from "@/design/tokens";
import { STORAGE_KEYS } from "@/lib/config";
import { useLocalStorage } from "./use-local-storage";
import { useMediaQuery } from "./use-media-query";

export type ThemePreference = "dark" | "light" | "system";
export type ResolvedTheme = "dark" | "light";

/**
 * Theme control. Light is the default and the designed-for case, in the brand
 * purple; dark is kept for people who prefer it. The resolved theme is written
 * to `data-theme` on the root element, which is the only thing the CSS reads.
 * The same default is repeated in index.html's first-paint script, and the two
 * must agree or the page flashes the other theme for a frame.
 */
export function useTheme() {
  const [preference, setPreference] = useLocalStorage<ThemePreference>(
    STORAGE_KEYS.theme,
    "light",
  );
  const systemPrefersLight = useMediaQuery("(prefers-color-scheme: light)");

  const resolved: ResolvedTheme =
    preference === "system"
      ? systemPrefersLight
        ? "light"
        : "dark"
      : preference;

  React.useEffect(() => {
    document.documentElement.setAttribute("data-theme", resolved);
    const meta = document.querySelector('meta[name="theme-color"]');
    const themeColor = token("--canvas");
    if (meta && themeColor) {
      meta.setAttribute("content", themeColor);
    }
  }, [resolved]);

  return { preference, setPreference, resolved } as const;
}

/** In-app motion override, layered on top of the OS setting. */
export function useMotionPreference() {
  const [reduced, setReduced] = useLocalStorage<boolean>(
    STORAGE_KEYS.motion,
    false,
  );

  React.useEffect(() => {
    const root = document.documentElement;
    if (reduced) root.setAttribute("data-motion", "reduced");
    else root.removeAttribute("data-motion");
  }, [reduced]);

  return { reduced, setReduced } as const;
}
