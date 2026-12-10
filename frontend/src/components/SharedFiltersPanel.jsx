import { useState } from "react";
import { Filter as FilterIcon, Plus, Trash2 } from "lucide-react";
import {
  useAdmissionFilters,
  useDeclareAdmissionFilters,
} from "../hooks/useAdmissionFilters";
import SharedFilterPreview, { MIN_SHARED_PATTERN } from "./SharedFilterPreview";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  IconButton,
  Input,
  QueryState,
  SkeletonCard,
} from "./ui";

/**
 * Filtros de admisión COMPARTIDOS (#106-#107). Se distinguen a propósito de los
 * de exclusión de esta página: aquellos son de tu perfil y afectan a tu
 * ranking; estos retiran ofertas de la base para todos.
 */
export default function SharedFiltersPanel() {
  const query = useAdmissionFilters();
  const declare = useDeclareAdmissionFilters();
  const [draft, setDraft] = useState("");
  const [previewing, setPreviewing] = useState(null);
  const filters = query.data?.filters ?? [];

  function remove(pattern) {
    // Quitar un filtro devuelve lo que retiró y aún no se ha purgado.
    declare.mutate(filters.map((f) => f.pattern).filter((p) => p !== pattern));
  }

  return (
    <section className="mt-5 space-y-3">
      <p className="text-sm text-text-secondary">
        Shared filters drop matching offers when they are downloaded and remove
        stored ones, for every profile. Removing a filter brings back what it
        removed within the last 24 hours.
      </p>
      <QueryState
        query={query}
        tieneDatos={filters.length > 0}
        cargando={<SkeletonCard />}
        vacio={
          <EmptyState
            icon={FilterIcon}
            title="No shared filters"
            description="Add a title pattern nobody wants, such as a job type you never apply to."
          />
        }
      >
        <ul className="space-y-2">
          {filters.map((f) => (
            <li key={f.id}>
              <Card padding="sm" className="flex items-center gap-3">
                <Badge variant="ink" size="xs">
                  title
                </Badge>
                <code className="min-w-0 flex-1 truncate font-mono text-sm font-medium text-text-primary">
                  “{f.pattern}”
                </code>
                <IconButton
                  aria-label={`Remove shared filter ${f.pattern}`}
                  variant="ghost"
                  size="sm"
                  disabled={declare.isPending}
                  onClick={() => remove(f.pattern)}
                  className="text-text-tertiary hover:bg-error-light hover:text-error"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </IconButton>
              </Card>
            </li>
          ))}
        </ul>
      </QueryState>
      {declare.isError && !previewing && (
        <p role="alert" className="text-sm text-error">
          Could not update the shared filters: {declare.error?.message}
        </p>
      )}

      {previewing ? (
        <SharedFilterPreview
          pattern={previewing}
          onDone={() => {
            setPreviewing(null);
            setDraft("");
          }}
          onCancel={() => setPreviewing(null)}
        />
      ) : (
        <form
          className="flex items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (draft.trim().length >= MIN_SHARED_PATTERN) setPreviewing(draft.trim());
          }}
        >
          <div className="min-w-0 flex-1">
            <Input
              label="New shared filter (title contains)"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder='e.g. "sales assistant"'
              maxLength={200}
              hint={`At least ${MIN_SHARED_PATTERN} characters. You will see what it removes before confirming.`}
            />
          </div>
          <Button
            type="submit"
            variant="primary"
            leftIcon={<Plus className="h-4 w-4" />}
            disabled={draft.trim().length < MIN_SHARED_PATTERN}
          >
            Preview
          </Button>
        </form>
      )}
    </section>
  );
}
