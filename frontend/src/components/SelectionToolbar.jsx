import { Filter, Trash2 } from "lucide-react";
import { Button } from "./ui";

/**
 * Barra de selección múltiple (#103-#104). «Marcar las mostradas» marca lo
 * que se VE, no todo el resultado: con paginación lo dice junto a la casilla.
 */
export default function SelectionToolbar({
  shownIds,
  total,
  selected,
  onChange,
  onDismiss,
  dismissing,
  search,
  onAddSearchToFilters,
}) {
  const allShown = shownIds.length > 0 && shownIds.every((id) => selected.has(id));
  const someShown = shownIds.some((id) => selected.has(id));

  function toggleAll() {
    onChange(allShown ? new Set() : new Set(shownIds));
  }

  return (
    <div
      role="toolbar"
      aria-label="Selection"
      className="mb-3 flex flex-wrap items-center gap-3 rounded-lg border border-border bg-surface-secondary px-3 py-2"
    >
      <label className="inline-flex items-center gap-2 text-sm text-text-secondary">
        <input
          type="checkbox"
          checked={allShown}
          ref={(el) => {
            if (el) el.indeterminate = someShown && !allShown;
          }}
          onChange={toggleAll}
          className="h-4 w-4 accent-ink"
        />
        Select the {shownIds.length} shown
        {total > shownIds.length && (
          <span className="text-text-tertiary">
            ({shownIds.length} of {total.toLocaleString()})
          </span>
        )}
      </label>
      <span aria-live="polite" className="text-sm text-text-tertiary">
        {selected.size > 0 && `${selected.size} selected`}
      </span>
      <div className="ml-auto flex items-center gap-2">
        {search && (
          <Button
            variant="ghost"
            size="sm"
            leftIcon={<Filter className="h-3.5 w-3.5" />}
            onClick={onAddSearchToFilters}
          >
            Add “{search}” to shared filters
          </Button>
        )}
        <Button
          variant="outline"
          size="sm"
          leftIcon={<Trash2 className="h-3.5 w-3.5" />}
          disabled={selected.size === 0}
          loading={dismissing}
          onClick={() => onDismiss([...selected])}
        >
          Dismiss selected
        </Button>
      </div>
    </div>
  );
}
