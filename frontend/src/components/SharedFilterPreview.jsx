import { useEffect } from "react";
import { AlertTriangle, Check, X } from "lucide-react";
import {
  useAdmissionFilterPreview,
  useAdmissionFilters,
  useDeclareAdmissionFilters,
} from "../hooks/useAdmissionFilters";
import { Badge, Button, Card } from "./ui";

// El servidor rechaza patrones más cortos: «dev» o «ai» retirarían media base.
export const MIN_SHARED_PATTERN = 4;

/**
 * Previsualización OBLIGATORIA antes de añadir un filtro compartido (#106):
 * cuántas ofertas retiraría, de qué portales, ejemplos y cuántas se salvan
 * porque alguien las conserva. Sólo después se puede confirmar.
 */
export default function SharedFilterPreview({ pattern, onDone, onCancel }) {
  const preview = useAdmissionFilterPreview();
  const filtersQuery = useAdmissionFilters();
  const declare = useDeclareAdmissionFilters();
  const trimmed = pattern.trim();
  const tooShort = trimmed.length < MIN_SHARED_PATTERN;
  const { mutate: runPreview } = preview;

  useEffect(() => {
    if (!tooShort) runPreview(trimmed);
  }, [trimmed, tooShort, runPreview]);

  const current = filtersQuery.data?.filters ?? [];
  const exists = current.some(
    (f) => f.pattern.toLowerCase() === trimmed.toLowerCase(),
  );
  const data = preview.data;

  function confirm() {
    declare.mutate((patterns) => [...new Set([...patterns, trimmed])], {
      onSuccess: () => onDone?.(),
    });
  }

  return (
    <Card
      padding="md"
      className="space-y-3"
      role="region"
      aria-label={`Shared filter preview for ${trimmed}`}
    >
      <header className="flex items-start gap-2">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-semibold text-text-primary">
            Add “{trimmed}” to the shared filters?
          </h3>
          <p className="mt-0.5 text-xs text-text-secondary">
            Shared filters apply to every profile: matching offers stop being
            downloaded and stored ones are removed for everyone. Offers someone
            applied to, saved, noted or generated a document for are kept, and
            school offers are never filtered.
          </p>
        </div>
      </header>

      {tooShort && (
        <p role="alert" className="text-sm text-error">
          Use at least {MIN_SHARED_PATTERN} characters: shorter patterns match far
          too much.
        </p>
      )}
      {exists && (
        <p role="status" className="text-sm text-text-secondary">
          This pattern is already a shared filter.
        </p>
      )}
      {preview.isPending && (
        <p role="status" className="text-sm text-text-tertiary">
          Counting matching offers…
        </p>
      )}
      {preview.isError && (
        <p role="alert" className="text-sm text-error">
          Preview failed: {preview.error?.message}
        </p>
      )}

      {filtersQuery.isError && (
        <p role="alert" className="text-sm text-error">
          Could not load the current shared filters: {filtersQuery.error?.message}
        </p>
      )}

      {data && (
        <div className="space-y-2 text-sm">
          <p role="status" className="text-text-primary">
            Would remove <strong>{data.would_archive.toLocaleString()}</strong>{" "}
            stored offer{data.would_archive !== 1 ? "s" : ""}
            {data.kept_by_user_state > 0 && (
              <>
                {" "}· {data.kept_by_user_state} kept because someone keeps them
              </>
            )}
            .
          </p>
          {Object.keys(data.by_source).length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(data.by_source)
                .sort((a, b) => b[1] - a[1])
                .map(([source, count]) => (
                  <Badge key={source} variant="neutral" size="xs">
                    {source} · {count}
                  </Badge>
                ))}
            </div>
          )}
          {data.samples.length > 0 && (
            <ul className="max-h-48 space-y-1 overflow-y-auto" aria-label="Examples">
              {data.samples.map((sample, i) => (
                <li
                  key={i}
                  className="rounded-md bg-surface-secondary px-3 py-1.5 text-xs"
                >
                  <span className="font-medium text-text-primary">{sample.title}</span>
                  {sample.company && (
                    <span className="text-text-tertiary"> — {sample.company}</span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {declare.isError && (
        <p role="alert" className="text-sm text-error">
          Could not save the filter: {declare.error?.message}
        </p>
      )}

      <div className="flex items-center justify-end gap-2 border-t border-border-light pt-3">
        <Button
          variant="ghost"
          size="sm"
          leftIcon={<X className="h-3.5 w-3.5" />}
          onClick={onCancel}
        >
          Cancel
        </Button>
        <Button
          variant="primary"
          size="sm"
          leftIcon={<Check className="h-3.5 w-3.5" />}
          disabled={tooShort || exists || !data || !filtersQuery.isSuccess}
          loading={declare.isPending}
          onClick={confirm}
        >
          Add shared filter
        </Button>
      </div>
    </Card>
  );
}
