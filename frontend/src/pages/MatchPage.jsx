import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Sparkles,
  AlertTriangle,
  ArrowRight,
  Inbox,
  Search,
  History,
} from "lucide-react";
import {
  LEGACY_FEED_LIMIT,
  useDismissals,
  useTitleTranslations,
  useMatchFacets,
  useMatchResults,
  useSubmitFeedback,
  useClearFeedback,
  useSubmitImplicit,
} from "../hooks/useMatch";
import DismissedPanel from "../components/DismissedPanel";
import SelectionToolbar from "../components/SelectionToolbar";
import SharedFilterPreview from "../components/SharedFilterPreview";
import { useProfile } from "../hooks/useProfile";
import MatchCard from "../components/MatchCard";
import CategoryTabs from "../components/CategoryTabs";
import {
  CATEGORIES,
  CATEGORY_MAP,
  groupByCategory,
} from "../utils/jobCategories";
import {
  Button,
  Input,
  LinkButton,
  PageHeader,
  EmptyState,
  MetricTile,
  SkeletonCard,
  cn,
} from "../components/ui";

// Umbral de «match fuerte» de la pantalla principal; el servidor usa el
// mismo valor al calcular `facets.strong_count`.
const STRONG_SCORE = 70;
// Tamaño de página de una categoría. En modo facetas es lo que se le pide al
// servidor; en legacy, lo que se pinta de la categoría ya descargada.
const PAGE_SIZE = 50;
// Espera tras la última tecla antes de buscar: cada búsqueda es una consulta
// al núcleo sin caché.
const SEARCH_DEBOUNCE_MS = 400;

export default function MatchPage() {
  const { data: profile, isLoading: profileLoading, isError: profileError } =
    useProfile();
  const [activeCategory, setActiveCategory] = useState(null);
  const [categoryOffset, setCategoryOffset] = useState(0);
  // #101: `searchInput` es lo tecleado; `q`, lo que se busca tras la pausa.
  const [searchInput, setSearchInput] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => {
      setQ(searchInput.trim());
      setCategoryOffset(0);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [searchInput]);
  // La selección pertenece a la VISTA (búsqueda, categoría y página): al
  // cambiar cualquiera, la de antes deja de aplicarse sin un efecto que la borre.
  const view = `${q}|${activeCategory}|${categoryOffset}`;
  const [selection, setSelection] = useState({ view, ids: new Set() });
  const selected = useMemo(
    () => (selection.view === view ? selection.ids : new Set()),
    [selection, view],
  );
  const setSelected = useCallback(
    (ids) => setSelection({ view, ids }),
    [view],
  );
  const [notice, setNotice] = useState(null);
  const [showTrash, setShowTrash] = useState(false);
  const [filterPattern, setFilterPattern] = useState(null);
  const facetsQuery = useMatchFacets(q);
  const facetsEnabled = facetsQuery.isSuccess;
  const legacyMode = facetsQuery.isError;
  const {
    data: results,
    isLoading: resultsLoading,
    isFetching: resultsFetching,
    isError,
    error,
  } = useMatchResults(
    facetsEnabled ? PAGE_SIZE : LEGACY_FEED_LIMIT,
    facetsEnabled ? categoryOffset : 0,
    facetsEnabled ? activeCategory : null,
    legacyMode || (facetsEnabled && (Boolean(activeCategory) || Boolean(q))),
    facetsEnabled ? q : "",
  );
  const searching = facetsEnabled && Boolean(q);

  const submitFeedback = useSubmitFeedback();
  const clearFeedback = useClearFeedback();
  const submitImplicit = useSubmitImplicit();

  // H12/T7 — RETIRADA la señal implícita `view_time`.
  //
  // Medía el tiempo que la PÁGINA estuvo abierta y se lo atribuía a
  // `data[0]`: la primera oferta del lote, que el usuario puede no haber
  // visto nunca (las tarjetas se pintan por categoría, y la pestaña inicial
  // ni siquiera es la primera). Era una señal falsa alimentando el ranking,
  // y una señal falsa es peor que ninguna.
  //
  // Medirlo de verdad exige `IntersectionObserver` por tarjeta: eso es una
  // funcionalidad nueva, no el arreglo de un defecto, y se decide aparte.

  const hasCvEmbedding = profile?.has_cv_embedding;
  const facets = facetsQuery.data;
  // Un array de dependencias se evalúa en CADA render, al margen del ternario
  // que protege el CUERPO del useMemo. Leer `facets.top_score` ahí dentro
  // revienta mientras la petición de facetas está en vuelo, porque `facets` es
  // undefined hasta que resuelve: dejaba `/match` en blanco en el primer render
  // (no hay ErrorBoundary que lo recoja). Se extraen aquí, con guarda, y los
  // useMemo dependen de estos escalares.
  const facetsTopScore = facets?.top_score;
  const facetsStrongCount = facets?.strong_count;
  const allMatches = useMemo(() => results?.data ?? [], [results?.data]);
  const total = facetsEnabled ? facets.total : (results?.total ?? 0);
  const hasMatches = total > 0;
  const isLoading =
    profileLoading ||
    facetsQuery.isLoading ||
    // Facetas de la búsqueda ANTERIOR: valen para no desmontar la pantalla,
    // no para afirmar que la nueva no tiene resultados.
    facetsQuery.isPlaceholderData ||
    (resultsLoading && (legacyMode || Boolean(activeCategory) || searching));

  const grouped = useMemo(() => groupByCategory(allMatches), [allMatches]);

  const watchlistMatches = useMemo(
    () =>
      allMatches
        .filter((m) => m.school_id)
        .sort(
          (a, b) =>
            b.score_final + (b.urgency_score || 0) -
            (a.score_final + (a.urgency_score || 0)),
        ),
    [allMatches],
  );

  const tabItems = useMemo(() => {
    if (facetsEnabled) {
      const items = [];
      if (facets.watchlist_count > 0) {
        items.push({
          id: "__watchlist",
          label: "Watchlist",
          fullLabel: "Watchlist",
          count: facets.watchlist_count,
        });
      }
      items.push(
        ...facets.categories
          .filter((category) => category.count > 0)
          .map((category) => ({
            id: category.id,
            label: category.short_label || category.label,
            fullLabel: category.label,
            shortLabel: category.short_label,
            count: category.count,
          })),
      );
      return items;
    }
    const items = [];
    if (watchlistMatches.length > 0) {
      items.push({
        id: "__watchlist",
        label: "Watchlist",
        shortLabel: "Watchlist",
        count: watchlistMatches.length,
      });
    }
    items.push(
      ...CATEGORIES.filter(
        (cat) => (grouped.get(cat.id) ?? []).length > 0,
      ).map((cat) => ({
        id: cat.id,
        label: cat.shortLabel || cat.label,
        shortLabel: cat.shortLabel,
        count: (grouped.get(cat.id) ?? []).length,
      })),
    );
    const otrosCount = (grouped.get("otros") ?? []).length;
    if (otrosCount > 0) {
      items.push({ id: "otros", label: "Other", count: otrosCount });
    }
    return items;
  }, [facets, facetsEnabled, grouped, watchlistMatches.length]);

  const activeTab = tabItems.find((item) => item.id === activeCategory);
  const categoryMatches = facetsEnabled
    ? allMatches
    : activeCategory === "__watchlist"
      ? watchlistMatches
      : activeCategory
        ? grouped.get(activeCategory) ?? []
        : [];
  // DT-148 A17: en modo facetas el servidor ya sirve la página; en legacy la
  // categoría llega ENTERA y se pintaba completa — cientos de tarjetas con su
  // SVG en cada cambio de estado de la página. Se pagina igual que con
  // facetas, con los mismos botones.
  const visibleMatches = facetsEnabled
    ? categoryMatches
    : categoryMatches.slice(categoryOffset, categoryOffset + PAGE_SIZE);
  const categoryTotal = facetsEnabled
    ? activeCategory
      ? (activeTab?.count ?? 0)
      : total
    : categoryMatches.length;
  const showList = Boolean(activeCategory) || searching;

  // DT-148 A17: estos dos recorrían las 3.000 ofertas en CADA render (el
  // resto de los agregados ya estaba memoizado desde L4/T7).
  const topScore = useMemo(
    () =>
      facetsEnabled
        ? Math.round(facetsTopScore)
        : allMatches.length > 0
          ? Math.round(Math.max(...allMatches.map((match) => match.score_final)))
          : 0,
    [facetsEnabled, facetsTopScore, allMatches],
  );
  const strongMatches = useMemo(
    () =>
      facetsEnabled
        ? facetsStrongCount
        : allMatches.filter((match) => match.score_final >= STRONG_SCORE).length,
    [facetsEnabled, facetsStrongCount, allMatches],
  );

  // L4/T7: estos tres se recreaban en CADA render, así que cambiaban de
  // identidad y el `memo(MatchCard)` no servía de nada: se repintaban las
  // 1.800 tarjetas por cualquier cambio de estado de la página.
  // `mutate` de react-query es estable entre renders; se extrae para que la
  // dependencia sea la función y no una expresión de miembro, que es lo que
  // el plugin de React no sabe memoizar.
  const { mutate: mutarFeedback } = submitFeedback;
  const { mutate: mutarBorradoFeedback } = clearFeedback;
  const { mutate: mutarImplicito } = submitImplicit;

  const handleFeedback = useCallback(
    ({ jobHash, feedback }) => mutarFeedback({ jobHash, feedback }),
    [mutarFeedback],
  );
  const handleClearFeedback = useCallback(
    ({ jobHash }) => mutarBorradoFeedback({ jobHash }),
    [mutarBorradoFeedback],
  );
  const { mutate: mutarDescartes, isPending: dismissing } = useDismissals();
  const dismiss = useCallback(
    (jobHashes, action = "dismiss") =>
      mutarDescartes(
        { jobHashes, action },
        {
          onSuccess: ({ applied }) =>
            setNotice(
              applied.length > 0 ? { action, jobHashes: applied } : null,
            ),
          onError: (err) => setNotice({ error: err.message }),
        },
      ),
    [mutarDescartes],
  );
  // Sólo se traduce cuando el usuario lo pide: las tarjetas visibles que aún
  // no tienen título en inglés (una página, como mucho 50).
  const { mutate: mutarTraducciones, isPending: translating } =
    useTitleTranslations();
  const untranslated = visibleMatches
    .filter((match) => !match.job_title_en)
    .map((match) => match.job_hash);
  const translateVisible = () =>
    mutarTraducciones(untranslated, {
      onSuccess: ({ stopped }) =>
        setNotice(
          stopped === "rate_limited"
            ? { message: "Translation quota used up for now. Try again later." }
            : stopped
              ? { message: "Translation is not available right now." }
              : null,
        ),
      onError: (err) => setNotice({ error: err.message }),
    });
  const handleDismissOne = useCallback((jobHash) => dismiss([jobHash]), [dismiss]);
  const toggleSelect = useCallback(
    (jobHash) => {
      const next = new Set(selected);
      if (next.has(jobHash)) next.delete(jobHash);
      else next.add(jobHash);
      setSelected(next);
    },
    [selected, setSelected],
  );

  const handleImplicit = useCallback(
    ({ jobHash, action, durationMs }) =>
      mutarImplicito({ jobHash, action, durationMs }),
    [mutarImplicito],
  );

  return (
    <div className="mx-auto max-w-5xl px-4 py-6 sm:px-6 sm:py-8">
      <PageHeader
        eyebrow="AI Matching"
        title="Your matches"
        description="Curated jobs ranked against your CV using semantic search, salary fit and recency."
      />

      {/* CV warning */}
      {/* A-31: `profileError` en la condición. Sin él, un fallo al cargar el
          perfil dejaba `hasCvEmbedding` en undefined y se pintaba «Upload your
          CV to unlock AI matching» a quien YA tiene CV subido — un error
          disfrazado de instrucción, que manda al usuario a repetir algo que ya
          hizo. */}
      {!profileLoading && !profileError && !hasCvEmbedding && (
        <div
          className={cn(
            "mt-6 flex items-start gap-3 rounded-xl border border-warning-border bg-warning-light p-4",
          )}
        >
          <AlertTriangle className="h-5 w-5 shrink-0 text-warning" aria-hidden="true" />
          <div className="flex-1">
            <p className="text-sm font-medium text-text-primary">
              Upload your CV to unlock AI matching
            </p>
            <p className="mt-0.5 text-sm text-text-secondary">
              Without an embedded CV, we can't compute semantic scores for jobs.
            </p>
          </div>
          <LinkButton
            to="/profile"
            variant="outline"
            size="sm"
            rightIcon={<ArrowRight className="h-3.5 w-3.5" />}
            className="shrink-0"
          >
            Go to Profile
          </LinkButton>
        </div>
      )}

      {/* Búsqueda y papelera (#101-#104) */}
      {facetsEnabled && (
        <div className="mt-6 flex flex-wrap items-end gap-3">
          <div className="min-w-0 flex-1">
            <Input
              type="search"
              label="Search your matches"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Title or company, e.g. “Sales Assistant”"
              leftIcon={<Search className="h-4 w-4" />}
              maxLength={200}
            />
          </div>
          <Button
            variant="outline"
            leftIcon={<History className="h-4 w-4" />}
            aria-expanded={showTrash}
            onClick={() => setShowTrash((v) => !v)}
          >
            Recently dismissed
          </Button>
        </div>
      )}
      {notice && (
        <div
          role="status"
          className={cn(
            "mt-4 flex items-center gap-3 rounded-lg border p-3 text-sm",
            notice.error
              ? "border-error-border bg-error-light text-error"
              : "border-border bg-surface-secondary text-text-primary",
          )}
        >
          <span className="flex-1">
            {notice.error
              ? `Could not update: ${notice.error}`
              : notice.message
                ? notice.message
                : notice.action === "dismiss"
                ? `Dismissed ${notice.jobHashes.length} offer${notice.jobHashes.length !== 1 ? "s" : ""}.`
                : `Restored ${notice.jobHashes.length} offer${notice.jobHashes.length !== 1 ? "s" : ""}.`}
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
      {showTrash && (
        <div className="mt-4">
          <DismissedPanel
            onRestore={(jobHashes) => dismiss(jobHashes, "restore")}
            restoring={dismissing}
          />
        </div>
      )}
      {filterPattern && (
        <div className="mt-4">
          <SharedFilterPreview
            pattern={filterPattern}
            onDone={() => setFilterPattern(null)}
            onCancel={() => setFilterPattern(null)}
          />
        </div>
      )}

      {/* Métricas */}
      {hasMatches && (
        <div className="mt-6 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <MetricTile label="Total matches" value={total.toLocaleString()} />
          <MetricTile label="Strong (≥70)" value={strongMatches} tone="success" />
          <MetricTile label="Top score" value={topScore} tone="ink" />
          <MetricTile label="Categories" value={tabItems.length} />
        </div>
      )}

      {/* Loading */}
      {isLoading && allMatches.length === 0 && (
        <div className="mt-6 space-y-3">
          {Array.from({ length: 4 }).map((_, i) => (
            <SkeletonCard key={i} />
          ))}
        </div>
      )}

      {/* Error */}
      {isError && (
        <div className="mt-6 rounded-xl border border-error-border bg-error-light p-4 text-sm text-error">
          Error loading results: {error?.message}
        </div>
      )}

      {/* Búsqueda sin resultados: no es «aún no hay matches» */}
      {!isLoading && !isError && !hasMatches && searching && (
        <p role="status" className="mt-6 text-sm text-text-secondary">
          No matches for “{q}”.
        </p>
      )}

      {/* Sin resultados */}
      {!isLoading && !isError && !hasMatches && !searching && (
        <div className="mt-6">
          <EmptyState
            icon={Sparkles}
            title={hasCvEmbedding ? "No matches yet" : "Add your CV first"}
            description={
              hasCvEmbedding
                ? "Matches are recomputed automatically when your CV or the job corpus changes."
                : "Upload your CV in your profile to get AI-powered job recommendations."
            }
            action={
              hasCvEmbedding ? null : (
                <LinkButton to="/profile" variant="primary">
                  Go to Profile
                </LinkButton>
              )
            }
          />
        </div>
      )}

      {/* Categorías */}
      {hasMatches && (
        <section className="mt-6">
          <div className="mb-3 flex items-end justify-between gap-3">
            <h2 className="text-sm font-medium text-text-secondary">
              Browse by category
            </h2>
            {activeCategory && (
              <button
                type="button"
                onClick={() => {
                  setActiveCategory(null);
                  setCategoryOffset(0);
                }}
                className="text-xs font-medium text-text-tertiary hover:text-text-primary"
              >
                Show all categories
              </button>
            )}
          </div>
          <CategoryTabs
            categories={tabItems}
            activeId={activeCategory}
            onChange={(category) => {
              setActiveCategory(category);
              setCategoryOffset(0);
            }}
          />
        </section>
      )}

      {/* Resultados de la categoría o de la búsqueda */}
      {showList && (
        <section className="mt-6">
          <header className="mb-3 flex items-center justify-between">
            <h2 className="text-base font-semibold tracking-tight text-text-primary">
              {activeCategory
                ? (activeTab?.fullLabel ??
                  activeTab?.label ??
                  CATEGORY_MAP[activeCategory]?.label ??
                  "Other")
                : `Results for “${q}”`}{" "}
              <span className="text-text-tertiary font-normal">
                · {categoryTotal}
              </span>
            </h2>
            {untranslated.length > 0 && (
              <Button
                variant="ghost"
                size="sm"
                disabled={translating}
                onClick={translateVisible}
              >
                {translating ? "Translating…" : "Translate titles"}
              </Button>
            )}
          </header>
          {facetsEnabled && visibleMatches.length > 0 && (
            <SelectionToolbar
              shownIds={visibleMatches.map((match) => match.job_hash)}
              total={categoryTotal}
              selected={selected}
              onChange={setSelected}
              onDismiss={(jobHashes) => dismiss(jobHashes)}
              dismissing={dismissing}
              search={q}
              onAddSearchToFilters={() => setFilterPattern(q)}
            />
          )}
          <div className="space-y-3">
            {visibleMatches.map((match) => (
              <MatchCard
                key={match.id}
                match={match}
                onFeedback={handleFeedback}
                onClearFeedback={handleClearFeedback}
                onImplicit={handleImplicit}
                onDismiss={facetsEnabled ? handleDismissOne : undefined}
                selected={selected.has(match.job_hash)}
                onToggleSelect={facetsEnabled ? toggleSelect : undefined}
              />
            ))}
          </div>
          {(categoryOffset > 0 ||
            categoryOffset + visibleMatches.length < categoryTotal) && (
            <div className="mt-4 flex justify-center gap-3">
              <Button
                variant="outline"
                disabled={categoryOffset === 0}
                onClick={() =>
                  setCategoryOffset((offset) => Math.max(0, offset - PAGE_SIZE))
                }
              >
                Previous
              </Button>
              <Button
                variant="outline"
                // R-26: con la página repidiéndose tras un descarte, avanzar
                // partiría de una lista que aún no se ha rellenado.
                disabled={
                  resultsFetching ||
                  categoryOffset + visibleMatches.length >= categoryTotal
                }
                onClick={() => setCategoryOffset((offset) => offset + PAGE_SIZE)}
              >
                Next
              </Button>
            </div>
          )}
        </section>
      )}

      {hasMatches && !showList && (
        <div className="mt-8 flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-surface px-6 py-10 text-center">
          <Inbox className="h-5 w-5 text-text-quaternary" aria-hidden="true" />
          <p className="text-sm text-text-secondary">
            Pick a category above to view its offers.
          </p>
        </div>
      )}
    </div>
  );
}
