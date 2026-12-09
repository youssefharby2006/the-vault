/**
 * The Vault | Routes
 * -----------------------------------------------------------------------------
 * Paths come from nav.config.ts so the router and the navigation cannot drift.
 * Route elements are lazy so the initial bundle is the shell only, which is
 * what makes the first paint fast on a LAN-served build.
 */

import { lazy, Suspense } from "react";
import { Navigate, createBrowserRouter } from "react-router-dom";

import { RedirectIfAuthenticated, RequireAuth } from "@/components/auth";
import { AppShell } from "@/components/layout";
import { Skeleton } from "@/components/ui/skeleton";
import {
  HOME_PATH,
  LOGIN_PATH,
  NAV_ITEMS,
  SIGNUP_PATH,
} from "@/navigation/nav.config";

const Pages = {
  ask: lazy(() => import("./pages").then((m) => ({ default: m.AskPage }))),
  "build-proposal": lazy(() =>
    import("./pages").then((m) => ({ default: m.ProposalPage })),
  ),
  history: lazy(() => import("./pages").then((m) => ({ default: m.HistoryPage }))),
  reports: lazy(() => import("./pages").then((m) => ({ default: m.ReportsPage }))),
  sources: lazy(() => import("./pages").then((m) => ({ default: m.SourcesPage }))),
  documents: lazy(() => import("./pages").then((m) => ({ default: m.DocumentsPage }))),
  "document-detail": lazy(() =>
    import("./pages").then((m) => ({ default: m.DocumentDetailPage })),
  ),
  gaps: lazy(() => import("./pages").then((m) => ({ default: m.GapsPage }))),
  activity: lazy(() => import("./pages").then((m) => ({ default: m.ActivityPage }))),
  trust: lazy(() => import("./pages").then((m) => ({ default: m.TrustPage }))),
  about: lazy(() => import("./pages").then((m) => ({ default: m.AboutPage }))),
  settings: lazy(() => import("./pages").then((m) => ({ default: m.SettingsPage }))),
} as const;

const AuthPages = {
  login: lazy(() => import("./pages/auth").then((m) => ({ default: m.LoginPage }))),
  signup: lazy(() => import("./pages/auth").then((m) => ({ default: m.SignupPage }))),
} as const;

const DesignSystemPage = lazy(() =>
  import("./pages").then((m) => ({ default: m.DesignSystemPage })),
);
const NotFoundPage = lazy(() =>
  import("./pages").then((m) => ({ default: m.NotFoundPage })),
);

/** Route-level fallback. Matches the page container's rhythm so the swap to
 *  real content does not shift layout. */
function RouteFallback() {
  return (
    <div className="mx-auto w-full max-w-content px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
      <div className="flex flex-col gap-3">
        <Skeleton className="h-3 w-24" />
        <Skeleton className="h-7 w-64" />
        <Skeleton className="h-4 w-full max-w-md" />
      </div>
    </div>
  );
}

/** Wraps a lazy element in the shared route fallback. */
function route(Component: React.ComponentType) {
  return (
    <Suspense fallback={<RouteFallback />}>
      <Component />
    </Suspense>
  );
}

export const router = createBrowserRouter([
  // The signed-out screens, outside the shell. Both bounce a person who
  // already has a session, since neither has anything to offer them.
  {
    element: <RedirectIfAuthenticated to={HOME_PATH} />,
    children: [
      { path: LOGIN_PATH, element: route(AuthPages.login) },
      { path: SIGNUP_PATH, element: route(AuthPages.signup) },
    ],
  },

  // Everything else needs a session. RequireAuth is a courtesy, not a
  // boundary: the boundary is the server, which answers 401 regardless of
  // what this router renders.
  {
    path: "/",
    element: <RequireAuth />,
    children: [
      {
        element: <AppShell />,
        children: [
          { index: true, element: <Navigate to={HOME_PATH} replace /> },

          // Generated from the navigation config. A destination added there is
          // routable here with no further edit.
          ...NAV_ITEMS.map((item) => {
            const Component = Pages[item.id as keyof typeof Pages];
            return {
              path: item.path.replace(/^\//, ""),
              element: (
                <Suspense fallback={<RouteFallback />}>
                  <Component />
                </Suspense>
              ),
            };
          }),

          {
            path: "design",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <DesignSystemPage />
              </Suspense>
            ),
          },
          {
            path: "*",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <NotFoundPage />
              </Suspense>
            ),
          },
        ],
      },
    ],
  },
]);
