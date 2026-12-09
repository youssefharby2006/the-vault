/**
 * The Vault | Page placeholder
 * -----------------------------------------------------------------------------
 * Every route resolves to this until its page is built. It exists so the shell,
 * the navigation, the responsive behaviour and the design tokens can all be
 * exercised end to end without any page being written, which is exactly the
 * scope of this increment.
 *
 * It is not a stub with lorem ipsum: it states which requirement the route
 * serves, so the next person opening the file knows what they are building.
 */

import { Construction } from "lucide-react";

import { PageContainer, PageHeader } from "@/components/layout";
import { EmptyState } from "@/components/common";
import { useDocumentTitle } from "@/hooks";

interface PagePlaceholderProps {
  title: string;
  eyebrow: string;
  description: string;
  /** The requirement or scope item this route serves, e.g. "FR-1 to FR-9". */
  requirement: string;
}

export function PagePlaceholder({
  title,
  eyebrow,
  description,
  requirement,
}: PagePlaceholderProps) {
  useDocumentTitle(title);

  return (
    <PageContainer>
      <PageHeader eyebrow={eyebrow} title={title} description={description} />
      <EmptyState
        icon={Construction}
        title="Not built yet"
        description={`This route is reserved for ${requirement}. The shell, tokens and navigation are in place; the page itself is the next increment.`}
      />
    </PageContainer>
  );
}
