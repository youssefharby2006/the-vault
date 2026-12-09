/**
 * The Vault | Mobile navigation
 * -----------------------------------------------------------------------------
 * The same Sidebar component inside a slide-over sheet. One navigation
 * implementation, two presentations: a second mobile-only nav would drift out
 * of step with the desktop one within a sprint.
 */

import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Sidebar } from "./Sidebar";
import { useSidebar } from "@/hooks";
import type { Role } from "@/types/domain";

export function MobileNav({ role }: { role?: Role }) {
  const { mobileOpen, setMobileOpen } = useSidebar();

  return (
    <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
      <SheetContent side="left" className="p-0">
        <SheetTitle className="sr-only">Navigation</SheetTitle>
        <Sidebar
          role={role}
          variant="sheet"
          onNavigate={() => {
            setMobileOpen(false);
          }}
        />
      </SheetContent>
    </Sheet>
  );
}
