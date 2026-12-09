import { Compass } from "lucide-react";
import { Link } from "react-router-dom";

import { EmptyState } from "@/components/common";
import { PageContainer } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { useDocumentTitle } from "@/hooks";
import { HOME_PATH } from "@/navigation/nav.config";

export function NotFoundPage() {
  useDocumentTitle("Page not found");

  return (
    <PageContainer>
      <EmptyState
        icon={Compass}
        title="That page does not exist"
        description="The link may be out of date. Go back to asking a question."
        action={
          <Button variant="primary" asChild>
            <Link to={HOME_PATH}>Ask a question</Link>
          </Button>
        }
      />
    </PageContainer>
  );
}
