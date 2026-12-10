import { cn } from "./ui";

// Chips de categoría reutilizables (MatchPage, SavedJobsPage).
// Recibe una lista de items {id, label, shortLabel?, count} y la categoría activa.
// A-55: son FILTROS de conmutación (pulsar el activo lo quita) sobre una
// misma lista, no pestañas con su panel: botones con `aria-pressed` dentro de
// un grupo. El patrón tablist anunciaba pestañas sin `tabpanel` ni flechas.
export default function CategoryTabs({
  categories,
  activeId,
  onChange,
  className,
  ariaLabel = "Categories",
}) {
  if (!categories || categories.length === 0) return null;

  return (
    <div
      role="group"
      aria-label={ariaLabel}
      className={cn("flex flex-wrap gap-1.5", className)}
    >
      {categories.map((cat) => {
        const isActive = activeId === cat.id;
        return (
          <button
            key={cat.id}
            type="button"
            aria-pressed={isActive}
            onClick={() => onChange(isActive ? null : cat.id)}
            className={cn(
              "group inline-flex items-center gap-1.5 rounded-full border h-8 px-3 text-xs font-medium",
              "transition-all duration-150",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ink focus-visible:ring-offset-2 focus-visible:ring-offset-surface-secondary",
              isActive
                ? "bg-ink text-text-inverse border-ink"
                : "bg-surface text-text-secondary border-border hover:border-border-strong hover:text-text-primary",
            )}
          >
            {/* Sólo las categorías de la taxonomía llevan letra delante;
                los items sintéticos ("__watchlist", "otros") se veían como
                «__watchlist Watchlist 5» (DT-148 A15). */}
            {cat.id && cat.id.length === 1 && (
              <span className="font-semibold tabular-nums">{cat.id}</span>
            )}
            <span className={cn(cat.shortLabel && "hidden sm:inline")}>
              {cat.label}
            </span>
            {cat.shortLabel && (
              <span className="sm:hidden">{cat.shortLabel}</span>
            )}
            <span
              className={cn(
                "inline-flex h-5 min-w-5 items-center justify-center rounded-full px-1.5 text-[10px] font-semibold tabular-nums",
                isActive
                  ? "bg-text-inverse/15 text-text-inverse"
                  : "bg-surface-tertiary text-text-secondary",
              )}
            >
              {cat.count}
            </span>
          </button>
        );
      })}
    </div>
  );
}
