import {
  keepPreviousData,
  useQuery,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import { matchApi } from "../config/api";

// Lote del modo de respaldo (sin facetas): el recorrido completo del feed.
export const LEGACY_FEED_LIMIT = 3000;

// `q` (#101): con búsqueda, las facetas cuentan sólo lo que la casa.
export function useMatchFacets(q = "") {
  return useQuery({
    queryKey: ["match-facets", { q }],
    queryFn: () => matchApi.getFacets({ q }),
    // R-27: cada búsqueda es otra clave. Sin los datos previos, la pantalla
    // perdía el buscador (y el foco) en cada pausa al teclear.
    placeholderData: keepPreviousData,
    retry: false,
  });
}

// Con facetas sirve una categoría paginada; sin ellas conserva el recorrido legacy.
export function useMatchResults(
  limit = 20,
  offset = 0,
  category = null,
  enabled = true,
  q = "",
) {
  return useQuery({
    queryKey: ["match-results", { limit, offset, category, q }],
    queryFn: () =>
      matchApi.getResults({ limit, offset, category, q, translate: false }),
    enabled,
    // Sólo dentro de la misma categoría (las ofertas de otra, bajo el título de
    // la recién elegida, serían falsas) y del mismo modo: con una página de 50
    // el respaldo calcularía agregados falsos.
    placeholderData: (previous, previousQuery) => {
      const before = previousQuery?.queryKey[1];
      return before?.category === category && before.limit === limit
        ? previous
        : undefined;
    },
  });
}

/**
 * A-52: aplica un feedback YA CONFIRMADO a las páginas de resultados en caché,
 * en vez de invalidar el prefijo `["match-results"]`. Invalidarlo volvía a
 * pedir cada página activa por cada pulgar —en modo respaldo, las 3.000 filas—.
 *
 * `thumbs_down` saca la oferta (el servidor ya la excluye del feed); cualquier
 * otro valor, `null` incluido, sólo cambia su campo `feedback`. Pura y
 * exportada para probarla sin montar react-query.
 */
export function conFeedbackAplicado(page, jobHash, feedback) {
  if (!Array.isArray(page?.data)) return page;
  if (feedback === "thumbs_down") {
    const data = page.data.filter((match) => match.job_hash !== jobHash);
    if (data.length === page.data.length) return page;
    const total = typeof page.total === "number" ? page.total - 1 : page.total;
    return { ...page, data, total };
  }
  return {
    ...page,
    data: page.data.map((match) =>
      match.job_hash === jobHash ? { ...match, feedback } : match,
    ),
  };
}

// R-26: quitar k ofertas corre la lista del servidor k posiciones, así que las
// páginas cortas se vuelven a pedir: si no, «Next» (offset + 50) se salta k. El
// respaldo de 3.000 filas no: contiene el feed entero, se pagina en cliente y
// repetirlo por cada descarte es justo lo que evitó A-52.
function invalidateShortPages(qc) {
  qc.invalidateQueries({
    queryKey: ["match-results"],
    predicate: ({ queryKey }) => queryKey[1].limit < LEGACY_FEED_LIMIT,
  });
}

function aplicarFeedback(qc, jobHash, feedback) {
  qc.setQueriesData({ queryKey: ["match-results"] }, (page) =>
    conFeedbackAplicado(page, jobHash, feedback),
  );
  if (feedback === "thumbs_down") invalidateShortPages(qc);
  // Las facetas traen los contadores por categoría y Saved su propia lista:
  // esas sí se recalculan en el servidor.
  qc.invalidateQueries({ queryKey: ["match-facets"] });
  qc.invalidateQueries({ queryKey: ["saved-jobs"] });
}

export function useSubmitFeedback() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ jobHash, feedback }) =>
      matchApi.submitFeedback(jobHash, feedback),
    onSuccess: (_data, { jobHash, feedback }) =>
      aplicarFeedback(qc, jobHash, feedback),
  });
}

export function useSubmitImplicit() {
  return useMutation({
    mutationFn: ({ jobHash, action, durationMs }) =>
      matchApi.submitImplicit(jobHash, action, durationMs),
  });
}

export function useClearFeedback() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ jobHash }) => matchApi.clearFeedback(jobHash),
    onSuccess: (_data, { jobHash }) => aplicarFeedback(qc, jobHash, null),
  });
}

export function useSavedJobs(limit = 100, offset = 0) {
  return useQuery({
    queryKey: ["saved-jobs", { limit, offset }],
    // A20-09: como la pantalla principal — títulos ya calentados, sin LLM en
    // el camino de la petición.
    queryFn: () => matchApi.getSaved({ limit, offset, translate: false }),
  });
}

/**
 * Quita de una página de resultados las ofertas descartadas. Pura y exportada
 * para probarla sin montar react-query.
 */
export function sinDescartadas(page, jobHashes) {
  if (!Array.isArray(page?.data)) return page;
  const gone = new Set(jobHashes);
  const data = page.data.filter((match) => !gone.has(match.job_hash));
  if (data.length === page.data.length) return page;
  const removed = page.data.length - data.length;
  const total = typeof page.total === "number" ? page.total - removed : page.total;
  return { ...page, data, total };
}

// #102: lo mismo para las páginas infinitas de la búsqueda del catálogo
// (`["jobs", …]`), cuyas ofertas se identifican por `hash`.
export function sinDescartadasDeBusqueda(data, jobHashes) {
  if (!Array.isArray(data?.pages)) return data;
  const gone = new Set(jobHashes);
  let removed = 0;
  const pages = data.pages.map((page) => {
    if (!Array.isArray(page?.data)) return page;
    const data = page.data.filter((job) => !gone.has(job.hash));
    removed += page.data.length - data.length;
    return data.length === page.data.length ? page : { ...page, data };
  });
  if (removed === 0) return data;
  return {
    ...data,
    pages: pages.map((page) =>
      typeof page?.total === "number"
        ? { ...page, total: page.total - removed }
        : page,
    ),
  };
}

// #102-#104: descartar o recuperar varias. Lo descartado sale de las páginas
// en caché al confirmarse; recuperar exige volver a pedirlas (la oferta
// reaparece en su sitio del ranking, que sólo el servidor conoce).
export function useDismissals() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ jobHashes, action }) =>
      matchApi.setDismissals(jobHashes, action),
    onSuccess: ({ applied }, { action }) => {
      if (action === "dismiss") {
        qc.setQueriesData({ queryKey: ["match-results"] }, (page) =>
          sinDescartadas(page, applied),
        );
        invalidateShortPages(qc);
        qc.setQueriesData({ queryKey: ["jobs"] }, (data) =>
          sinDescartadasDeBusqueda(data, applied),
        );
      } else {
        qc.invalidateQueries({ queryKey: ["match-results"] });
        qc.invalidateQueries({ queryKey: ["jobs"] });
      }
      qc.invalidateQueries({ queryKey: ["match-facets"] });
      qc.invalidateQueries({ queryKey: ["match-dismissed"] });
    },
  });
}

// Pone en las páginas ya cargadas los títulos recién traducidos, sin volver a
// pedir el feed. Una traducción idéntica al original no se muestra (mismo
// criterio que el BFF).
export function conTraducciones(page, translations) {
  if (!Array.isArray(page?.data)) return page;
  let changed = false;
  const data = page.data.map((match) => {
    const en = translations[match.job_hash];
    if (!en || en.trim() === (match.job_title ?? "").trim()) return match;
    changed = true;
    return { ...match, job_title_en: en };
  });
  return changed ? { ...page, data } : page;
}

export function useTitleTranslations() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (jobHashes) => matchApi.translateTitles(jobHashes),
    onSuccess: ({ translations }) => {
      qc.setQueriesData({ queryKey: ["match-results"] }, (page) =>
        conTraducciones(page, translations),
      );
    },
  });
}

export function useDismissed(enabled = true) {
  return useQuery({
    queryKey: ["match-dismissed"],
    queryFn: () => matchApi.getDismissed(),
    enabled,
  });
}
