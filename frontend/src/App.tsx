/**
 * The Vault | Application root
 * -----------------------------------------------------------------------------
 * Providers only.
 *
 * AuthProvider sits outside the router on purpose. The session is asked for
 * once per page load, not once per route: putting it inside the router would
 * re-check it on every navigation, and the route guard needs an answer that is
 * already settled by the time it renders.
 */

import { RouterProvider } from "react-router-dom";

import { TooltipProvider } from "@/components/ui/tooltip";
import { AuthProvider, useMotionPreference, useTheme } from "@/hooks";
import { router } from "./router";

export default function App() {
  // Both hooks write an attribute on the root element and own nothing else, so
  // theming stays a single attribute flip with no stylesheet swap.
  useTheme();
  useMotionPreference();

  return (
    <AuthProvider>
      <TooltipProvider>
        <RouterProvider router={router} />
      </TooltipProvider>
    </AuthProvider>
  );
}
