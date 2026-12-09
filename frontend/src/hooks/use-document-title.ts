import * as React from "react";

import { APP } from "@/lib/config";

/** Sets the tab title. Page name first, product second, as browsers truncate. */
export function useDocumentTitle(title?: string) {
  React.useEffect(() => {
    document.title = title ? `${title} | ${APP.name}` : APP.name;
  }, [title]);
}
