/**
 * The Vault | Layout for the signed-out screens
 * -----------------------------------------------------------------------------
 * Deliberately not the app shell. There is no sidebar, no topbar and no chat
 * history on these pages, because none of them mean anything before there is a
 * person to attach them to, and rendering an empty rail behind a login form
 * reads as a broken app rather than a locked one.
 *
 * The residency statement is here for the same reason it is in the sidebar
 * footer: it is the fact that makes a consultant willing to type client detail
 * into this thing, and the login screen is where they first meet it.
 */

import { Check } from "lucide-react";

import { VaultLogoStacked } from "@/assets/brand/VaultLogo";
import { cn } from "@/lib/utils";

interface AuthLayoutProps {
  title: string;
  /** One sentence saying what this screen is for. */
  description?: string;
  children: React.ReactNode;
  /** Sign-up prompt, alternate action, that sort of thing. */
  footer?: React.ReactNode;
}

export function AuthLayout({ title, description, children, footer }: AuthLayoutProps) {
  return (
    <div className="flex min-h-dvh flex-col bg-canvas">
      <a href="#auth-form" className="skip-link text-sm font-medium">
        Skip to form
      </a>

      <main
        id="auth-form"
        tabIndex={-1}
        className="flex flex-1 flex-col items-center justify-center px-4 py-10 focus-visible:outline-none sm:px-6"
      >
        <div className="flex w-full max-w-[26rem] flex-col gap-8">
          <VaultLogoStacked />

          <div
            className={cn(
              "flex flex-col gap-6 rounded-xl border border-border p-6 sm:p-7",
              "bg-surface-raised shadow-overlay",
            )}
          >
            <header className="flex flex-col gap-1.5">
              <h1 className="text-primary text-xl leading-tight font-semibold tracking-tight">
                {title}
              </h1>
              {description ? (
                <p className="text-secondary text-sm">{description}</p>
              ) : null}
            </header>

            {children}
          </div>

          {footer ? (
            <div className="text-secondary text-center text-sm">{footer}</div>
          ) : null}

          {/* Small, permanent, load bearing. */}
          <div className="flex items-center justify-center gap-2">
            <Check className="size-3.5 shrink-0 text-ok" />
            <span className="text-tertiary text-caption">
              Running on company hardware. Nothing you ask leaves the building.
            </span>
          </div>
        </div>
      </main>
    </div>
  );
}
