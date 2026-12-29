// Is the Command center on for me? Used by On call and the Sales board
// (2026-12-28). The server decides; if it can't say, the tab just isn't there.
import { useEffect, useState } from "react";
import { salesDesk, type DeskStatus } from "@/lib/salesDesk";
import { board3, type Board3Status } from "@/lib/salesBoard3";

export function useCommandCenter() {
  const [s, set] = useState<{ desk: DeskStatus | null; three: Board3Status | null }>({ desk: null, three: null });
  useEffect(() => {
    let live = true;
    Promise.all([salesDesk.status(), board3.status().catch(() => null)])
      .then(([desk, three]) => { if (live) set({ desk, three }); }).catch(() => {});
    return () => { live = false; };
  }, []);
  return s;
}
