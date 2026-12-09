import { Moon, Sun } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useTheme } from "@/hooks";
import { cn } from "@/lib/utils";

/**
 * The Vault | Theme toggle
 * -----------------------------------------------------------------------------
 * One button, two states. Dark is the product's designed case, so this is a
 * direct switch rather than a three-way menu: a dropdown to change one boolean
 * costs a click and a decision for no benefit.
 *
 * `useTheme` still supports a `system` preference and nothing here removes it.
 * If it needs surfacing it belongs in Settings, not in a topbar control that
 * exists to be pressed without thinking.
 *
 * The two icons are stacked and crossfaded rather than swapped, so the control
 * does not reflow and the change reads as one object turning over.
 */
export function ThemeToggle() {
  const { resolved, setPreference } = useTheme();
  const isDark = resolved === "dark";
  const next = isDark ? "light" : "dark";

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={() => {
            setPreference(next);
          }}
          aria-label={`Switch to ${next} theme`}
          className="relative text-tertiary"
        >
          <Sun
            aria-hidden
            className={cn(
              "absolute transition-[opacity,transform] duration-[240ms] ease-out",
              isDark
                ? "scale-75 rotate-90 opacity-0"
                : "scale-100 rotate-0 opacity-100",
            )}
          />
          <Moon
            aria-hidden
            className={cn(
              "absolute transition-[opacity,transform] duration-[240ms] ease-out",
              isDark
                ? "scale-100 rotate-0 opacity-100"
                : "scale-75 -rotate-90 opacity-0",
            )}
          />
        </Button>
      </TooltipTrigger>
      <TooltipContent>Switch to {next} theme</TooltipContent>
    </Tooltip>
  );
}
