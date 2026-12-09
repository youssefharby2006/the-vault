/**
 * The Vault | Route protection
 * -----------------------------------------------------------------------------
 * Wraps the app shell. Everything inside it needs a session.
 *
 * Two details that are the whole value of this component:
 *
 *   1. It waits for `loading` before deciding. Redirecting while the session is
 *      still being fetched would bounce every signed-in person to the login
 *      screen on every cold load.
 *   2. It remembers where they were going. Someone who follows a link to a
 *      cited answer and gets stopped at sign-in lands on that answer
 *      afterwards, not on the home page.
 *
 * This is not a security boundary. The server is. A person who edits their way
 * past this gets an app shell whose every request returns 401.
 */

import { Navigate, Outlet, useLocation } from "react-router-dom";

import { VaultMark } from "@/assets/brand/VaultMark";
import { useAuth } from "@/hooks";
import { LOGIN_PATH } from "@/navigation/nav.config";

export function RequireAuth() {
  const { status } = useAuth();
  const location = useLocation();

  if (status === "loading") return <SessionCheck />;

  if (status === "anonymous") {
    return (
      <Navigate
        to={LOGIN_PATH}
        replace
        // Where they were headed, so sign-in can finish the journey. Passed in
        // router state rather than a query string: it never reaches a server
        // log, and it cannot be pointed at another origin.
        state={{ from: `${location.pathname}${location.search}` }}
      />
    );
  }

  return <Outlet />;
}

/**
 * Shown only while the session is being checked, which is normally one frame.
 *
 * Deliberately not a skeleton of the app: this is the moment where the answer
 * might be "sign in", and drawing a fake sidebar that then vanishes is worse
 * than a mark and a line of text.
 */
function SessionCheck() {
  return (
    <div className="grid min-h-dvh place-items-center bg-canvas">
      <div className="flex flex-col items-center gap-4">
        <VaultMark size={36} className="text-accent" animated />
        <p className="text-tertiary text-caption" role="status">
          Checking your session
        </p>
      </div>
    </div>
  );
}

/**
 * The opposite guard, for the sign-in screens themselves.
 *
 * Without it, a signed-in person who navigates to /login sees a form asking
 * them to do something they have already done.
 */
export function RedirectIfAuthenticated({ to }: { to: string }) {
  const { status } = useAuth();

  if (status === "loading") return <SessionCheck />;
  if (status === "authenticated") return <Navigate to={to} replace />;

  return <Outlet />;
}
