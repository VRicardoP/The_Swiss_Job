import { RotateCcw } from "lucide-react";
import { useDismissed } from "../hooks/useMatch";
import { Button, Card, QueryState, SkeletonCard } from "./ui";

/** Papelera (#102-#104): lo descartado que aún se puede recuperar. */
export default function DismissedPanel({ onRestore, restoring }) {
  const query = useDismissed();
  const items = query.data?.items ?? [];
  const hours = query.data?.undo_hours ?? 24;

  return (
    <Card padding="md" className="space-y-3" role="region" aria-label="Recently dismissed">
      <header>
        <h3 className="text-sm font-semibold text-text-primary">Recently dismissed</h3>
        <p className="text-xs text-text-secondary">
          Offers you dismissed in the last {hours} hours. After that, a dismissal is
          final for you.
        </p>
      </header>
      <QueryState
        query={query}
        tieneDatos={items.length > 0}
        cargando={<SkeletonCard />}
        vacio={<p className="text-sm text-text-tertiary">Nothing dismissed recently.</p>}
      >
        <ul className="space-y-1.5">
          {items.map((item) => (
            <li
              key={item.job_hash}
              className="flex items-center gap-3 rounded-md bg-surface-secondary px-3 py-2 text-sm"
            >
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium text-text-primary">{item.title}</p>
                <p className="truncate text-xs text-text-tertiary">
                  {[item.company, item.source].filter(Boolean).join(" · ")}
                </p>
              </div>
              <Button
                variant="ghost"
                size="sm"
                leftIcon={<RotateCcw className="h-3.5 w-3.5" />}
                disabled={restoring}
                onClick={() => onRestore([item.job_hash])}
              >
                Restore
              </Button>
            </li>
          ))}
        </ul>
      </QueryState>
    </Card>
  );
}
