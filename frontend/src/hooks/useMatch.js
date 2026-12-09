import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { matchApi } from "../config/api";

export function useMatchFacets() {
  return useQuery({
    queryKey: ["match-facets"],
    queryFn: () => matchApi.getFacets(),
    retry: false,
  });
}

// Con facetas sirve una categoría paginada; sin ellas conserva el recorrido legacy.
export function useMatchResults(
  limit = 20,
  offset = 0,
  category = null,
  enabled = true,
) {
  return useQuery({
    queryKey: ["match-results", { limit, offset, category }],
    queryFn: () =>
      matchApi.getResults({ limit, offset, category, translate: false }),
    enabled,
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

function aplicarFeedback(qc, jobHash, feedback) {
  qc.setQueriesData({ queryKey: ["match-results"] }, (page) =>
    conFeedbackAplicado(page, jobHash, feedback),
  );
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
