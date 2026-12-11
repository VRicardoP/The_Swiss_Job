import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Search, SlidersHorizontal, X, Briefcase } from "lucide-react";
import { useSearchStore } from "../stores/searchStore";
import { useJobSearch } from "../hooks/useJobSearch";
import { useDismissals } from "../hooks/useMatch";
import JobCard from "../components/JobCard";
import FilterPanel from "../components/FilterPanel";
import {
  Badge,
  Button,
  EmptyState,
  SkeletonCard,
  cn,
} from "../components/ui";

function useDebounce(callback, delay) {
  const timer = useRef(null);
  // DT-148 A16: sin cleanup, el temporizador pendiente disparaba el callback
  // después de desmontar la página.
  useEffect(() => () => clearTimeout(timer.current), []);
  return useCallback(
    (value) => {
      clearTimeout(timer.current);
      timer.current = setTimeout(() => callback(value), delay);
    },
    [callback, delay],
  );
}

// Definición de chips de filtros activos (etiqueta legible + acción de borrado)
/**
 * Los chips de los filtros ACTIVOS.
 *
 * A-36 — leía SEIS campos que el store no modela: `canton`, `language`,
 * `seniority`, `contractType`, `salaryMin` y `salaryMax`, con sus seis setters.
 * `searchStore` modela exactamente `q`, `source`, `location` y `remoteOnly`
 * desde que DT-148 A18-01 retiró los cuatro desplegables, y
 * `hooks/useJobSearch.test.js` lo FIJA con un test que lista esos campos: o
 * sea, el propio repo probaba que estos chips no podían activarse nunca. 40
 * líneas muertas.
 *
 * Y el efecto visible no era sólo código muerto: **`location` no tenía chip**.
 * Es el filtro que A18-01 puso como sustituto de los cuatro retirados y el
 * único que el núcleo aplica sobre el 100 % de las canónicas (el `canton` sólo
 * está en el 8,5 %, medido). Quien escribía «Zürich» no veía ningún chip, el
 * badge del botón «Filters» no lo contaba, y la única forma de quitarlo era
 * «Clear all» o reabrir el panel.
 */
function useActiveFilterChips() {
  const s = useSearchStore();
  const chips = [];
  if (s.source)
    chips.push({
      key: "source",
      label: `Source: ${s.source}`,
      clear: () => s.setSource(""),
    });
  if (s.location)
    chips.push({
      key: "location",
      label: `Location: ${s.location}`,
      clear: () => s.setLocation(""),
    });
  if (s.remoteOnly)
    chips.push({
      key: "remote",
      label: "Remote only",
      clear: () => s.setRemoteOnly(false),
    });
  return chips;
}

export default function SearchPage() {
  const { q, setQ, setFiltersOpen, resetFilters } = useSearchStore();
  const chips = useActiveFilterChips();

  const {
    data,
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage,
    isLoading,
    isError,
    error,
  } = useJobSearch();

  // #102: descartar desde la búsqueda, con «Undo» como en /match. La oferta
  // sale de las páginas cargadas en `useDismissals`; el servidor ya la excluye.
  const [notice, setNotice] = useState(null);
  const { mutate: mutarDescartes, isPending: dismissing } = useDismissals();
  const dismiss = useCallback(
    (jobHashes, action = "dismiss") =>
      mutarDescartes(
        { jobHashes, action },
        {
          onSuccess: ({ applied }) =>
            setNotice(applied.length > 0 ? { action, jobHashes: applied } : null),
          onError: (err) => setNotice({ error: err.message }),
        },
      ),
    [mutarDescartes],
  );
  const handleDismissOne = useCallback((jobHash) => dismiss([jobHash]), [dismiss]);

  const sentinelRef = useRef(null);
  const debouncedSetQ = useDebounce(setQ, 300);
  // DT-148 A16: la caja era `defaultValue`, o sea NO controlada: «Clear all» y
  // «Clear filters» vaciaban el store y relanzaban la búsqueda, pero el texto
  // seguía escrito en pantalla. Ahora la caja es controlada y se sincroniza
  // con el store DURANTE EL RENDER (el patrón de ProfilePage: un `useEffect`
  // con setState provoca un render en cascada y el lint lo rechaza). El
  // espejo local existe para que el store —y con él la búsqueda— sólo se
  // escriba con el debounce, no en cada tecla.
  const [texto, setTexto] = useState(q);
  const [qReflejada, setQReflejada] = useState(q);
  if (qReflejada !== q) {
    setQReflejada(q);
    setTexto(q);
  }

  useEffect(() => {
    const sentinel = sentinelRef.current;
    if (!sentinel) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0].isIntersecting && hasNextPage && !isFetchingNextPage) {
          fetchNextPage();
        }
      },
      { rootMargin: "200px" },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  const jobs = useMemo(
    () => data?.pages.flatMap((page) => page.data) ?? [],
    [data?.pages],
  );
  const total = data?.pages[0]?.total ?? 0;
  const hasActiveFilters = chips.length > 0;

  return (
    <div>
      {/* Command bar (sticky) */}
      <div className="sticky top-14 z-30 border-b border-border bg-surface/85 backdrop-blur-lg sm:top-16">
        <div className="mx-auto max-w-4xl px-4 py-3 sm:px-6 sm:py-4">
          <div className="flex items-stretch gap-2">
            <label className="relative flex-1">
              <span className="sr-only">Search jobs</span>
              <Search
                className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-text-tertiary"
                aria-hidden="true"
              />
              <input
                type="text"
                value={texto}
                onChange={(e) => {
                  setTexto(e.target.value);
                  debouncedSetQ(e.target.value);
                }}
                placeholder="Search jobs, skills or companies"
                className={cn(
                  "h-11 w-full rounded-lg border border-border bg-surface pl-10 pr-3 text-sm",
                  "placeholder:text-text-quaternary text-text-primary",
                  "transition-all duration-150",
                  "focus:outline-none focus:border-ink focus:shadow-ring",
                )}
              />
            </label>

            {/* DT-148 A18-01: aquí había un selector de orden con cuatro
                opciones y TRES devolvían 501 — el `/v1` sólo ordena por
                `newest`, que es lo que ya se sirve. Un desplegable en el que
                tres de cuatro opciones dan error no es una opción. */}

            <Button
              variant="secondary"
              size="lg"
              leftIcon={<SlidersHorizontal className="h-4 w-4" />}
              onClick={() => setFiltersOpen(true)}
            >
              <span className="hidden sm:inline">Filters</span>
              {hasActiveFilters && (
                <Badge variant="solid" size="xs" className="ml-1">
                  {chips.length}
                </Badge>
              )}
            </Button>
          </div>

          {/* Filtros activos + total */}
          {(hasActiveFilters || !isLoading) && (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {!isLoading && (
                <span className="text-xs font-medium text-text-tertiary tabular-nums">
                  {total.toLocaleString()} job{total !== 1 ? "s" : ""}
                </span>
              )}

              {hasActiveFilters && (
                <>
                  <span className="hidden h-3.5 w-px bg-border sm:inline" aria-hidden="true" />
                  {chips.map((chip) => (
                    <button
                      key={chip.key}
                      type="button"
                      onClick={chip.clear}
                      className={cn(
                        "inline-flex items-center gap-1 rounded-full border border-border bg-surface",
                        "h-7 pl-2.5 pr-1.5 text-xs font-medium text-text-secondary",
                        "transition-colors hover:border-ink hover:text-text-primary",
                      )}
                    >
                      {chip.label}
                      <X className="h-3 w-3" aria-hidden="true" />
                    </button>
                  ))}
                  <button
                    type="button"
                    onClick={resetFilters}
                    className="text-xs font-medium text-text-tertiary underline-offset-4 hover:text-text-primary hover:underline"
                  >
                    Clear all
                  </button>
                </>
              )}

            </div>
          )}
        </div>
      </div>

      {/* Listado */}
      <div className="mx-auto max-w-4xl px-4 py-5 sm:px-6 sm:py-6">
        {notice && (
          <div
            role="status"
            className={cn(
              "mb-4 flex items-center gap-3 rounded-lg border p-3 text-sm",
              notice.error
                ? "border-error-border bg-error-light text-error"
                : "border-border bg-surface-secondary text-text-primary",
            )}
          >
            <span className="flex-1">
              {notice.error
                ? `Could not update: ${notice.error}`
                : notice.action === "dismiss"
                  ? "Offer dismissed."
                  : "Offer restored."}
            </span>
            {notice.action === "dismiss" && (
              <Button
                variant="ghost"
                size="sm"
                disabled={dismissing}
                onClick={() => dismiss(notice.jobHashes, "restore")}
              >
                Undo
              </Button>
            )}
            <button
              type="button"
              onClick={() => setNotice(null)}
              className="text-xs text-text-tertiary hover:text-text-primary"
            >
              Close
            </button>
          </div>
        )}

        {isLoading && (
          <div className="space-y-3">
            {Array.from({ length: 6 }).map((_, i) => (
              <SkeletonCard key={i} />
            ))}
          </div>
        )}

        {isError && (
          <div className="rounded-xl border border-error-border bg-error-light p-4 text-sm text-error">
            <p className="font-medium">Error loading jobs</p>
            <p className="mt-0.5 text-error/80">{error?.message}</p>
          </div>
        )}

        {!isLoading && !isError && jobs.length === 0 && (
          <EmptyState
            icon={Briefcase}
            title="No jobs match your search"
            description="Try removing some filters or broadening your query to see more results."
            action={
              hasActiveFilters && (
                <Button variant="primary" onClick={resetFilters}>
                  Clear filters
                </Button>
              )
            }
          />
        )}

        {!isLoading && !isError && jobs.length > 0 && (
          <div className="space-y-3">
            {jobs.map((job) => (
              <JobCard key={job.hash} job={job} onDismiss={handleDismissOne} />
            ))}
          </div>
        )}

        <div ref={sentinelRef} className="h-6" />

        {isFetchingNextPage && (
          <div className="flex justify-center py-6">
            <div className="h-5 w-5 animate-spin rounded-full border-2 border-border border-t-ink" />
          </div>
        )}
      </div>

      <FilterPanel />
    </div>
  );
}
