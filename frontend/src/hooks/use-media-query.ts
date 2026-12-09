import * as React from "react";

import { BREAKPOINT, type Breakpoint } from "@/design/tokens";

/** Subscribes to a media query. Returns false during SSR. */
export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = React.useState(() =>
    typeof window === "undefined" ? false : window.matchMedia(query).matches,
  );

  React.useEffect(() => {
    const list = window.matchMedia(query);
    const onChange = (event: MediaQueryListEvent) => {
      setMatches(event.matches);
    };
    setMatches(list.matches);
    list.addEventListener("change", onChange);
    return () => {
      list.removeEventListener("change", onChange);
    };
  }, [query]);

  return matches;
}

/** True at or above the named breakpoint. */
export function useBreakpoint(breakpoint: Breakpoint): boolean {
  return useMediaQuery(`(min-width: ${String(BREAKPOINT[breakpoint])}px)`);
}

/** The shell switches from overlay navigation to a persistent rail at lg. */
export function useIsDesktop(): boolean {
  return useBreakpoint("lg");
}

/** True when the operating system asks for less motion. */
export function usePrefersReducedMotion(): boolean {
  return useMediaQuery("(prefers-reduced-motion: reduce)");
}
