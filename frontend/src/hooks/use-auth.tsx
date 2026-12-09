/**
 * The Vault | Session state
 * -----------------------------------------------------------------------------
 * One provider at the root holds who is signed in, and every consumer reads it
 * from here rather than asking the server again.
 *
 * The important state is `status`, and it has three values rather than two.
 * `loading` is the one that matters: on the first paint the app does not yet
 * know whether there is a session, and treating that as "signed out" would
 * bounce a signed-in person to the login screen for a few hundred milliseconds
 * every time they open the app. Route protection waits for `loading` to end.
 */

import * as React from "react";

import {
  fetchPolicy,
  fetchSession,
  logIn as apiLogIn,
  logOut as apiLogOut,
  signUp as apiSignUp,
  type AuthPolicy,
  type SessionUser,
} from "@/lib/auth";
import { clearConversations, loadConversations } from "@/lib/conversations";
import type { Role } from "@/types/domain";

export type AuthStatus = "loading" | "authenticated" | "anonymous";

interface AuthContextValue {
  readonly status: AuthStatus;
  readonly user: SessionUser | null;
  /** Convenience for the many components that only want the role claim. */
  readonly role: Role;
  /** What the server will accept at signup. Null until it has been asked. */
  readonly policy: AuthPolicy | null;
  logIn: (email: string, password: string) => Promise<SessionUser>;
  /** Creates the account and signs it in, in one round trip. */
  signUp: (input: {
    email: string;
    password: string;
    fullName: string;
  }) => Promise<SessionUser>;
  logOut: () => Promise<void>;
  /** Re-reads /api/auth/me. Used after anything that changes the session. */
  refresh: () => Promise<void>;
}

const AuthContext = React.createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = React.useState<AuthStatus>("loading");
  const [user, setUser] = React.useState<SessionUser | null>(null);
  const [policy, setPolicy] = React.useState<AuthPolicy | null>(null);

  const refresh = React.useCallback(async () => {
    try {
      const session = await fetchSession();
      setUser(session?.user ?? null);
      setStatus(session ? "authenticated" : "anonymous");

      // Conversations belong to a person, so the session is what decides
      // whether there are any to hold. Doing this here rather than in the
      // store means there is exactly one place that knows who is signed in.
      if (session) {
        void loadConversations();
      } else {
        clearConversations();
      }
    } catch {
      // Unreachable server or an unreadable answer. Anonymous is the safe
      // reading: it shows the sign-in screen, which is recoverable, rather
      // than an app shell whose every request will fail.
      setUser(null);
      setStatus("anonymous");
      clearConversations();
    }
  }, []);

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  // Fetched once alongside the session, not per form, so the sign-up page can
  // render its domain hint on first paint instead of after a spinner.
  React.useEffect(() => {
    let cancelled = false;
    void fetchPolicy()
      .then((value) => {
        if (!cancelled) setPolicy(value);
      })
      .catch(() => {
        // The forms fall back to their built-in rules. They will still be
        // enforced on the server.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const logIn = React.useCallback(async (email: string, password: string) => {
    const session = await apiLogIn(email, password);
    setUser(session.user);
    setStatus("authenticated");
    void loadConversations();
    return session.user;
  }, []);

  const signUp = React.useCallback(
    async (input: { email: string; password: string; fullName: string }) => {
      // The server opens the session, so this is the same landing as a sign-in
      // rather than a second round trip that could fail on its own.
      const session = await apiSignUp(input);
      setUser(session.user);
      setStatus("authenticated");
      void loadConversations();
      return session.user;
    },
    [],
  );

  const logOut = React.useCallback(async () => {
    await apiLogOut();
    setUser(null);
    setStatus("anonymous");
    // Before the next person signs in on the same machine. A shared laptop
    // showing the previous consultant's client questions in the sidebar is the
    // failure this one line exists to prevent.
    clearConversations();
  }, []);

  const value = React.useMemo<AuthContextValue>(
    () => ({
      status,
      user,
      role: user?.role ?? "employee",
      policy,
      logIn,
      signUp,
      logOut,
      refresh,
    }),
    [status, user, policy, logIn, signUp, logOut, refresh],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = React.useContext(AuthContext);
  if (!value) {
    throw new Error("useAuth must be used inside <AuthProvider>.");
  }
  return value;
}
