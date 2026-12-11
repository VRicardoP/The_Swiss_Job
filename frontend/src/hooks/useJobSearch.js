import { useInfiniteQuery } from "@tanstack/react-query";
import { jobsApi } from "../config/api";
import { useSearchStore } from "../stores/searchStore";

// #102: el siguiente offset es lo que hay en pantalla, no `offset + limit`.
// El servidor excluye lo descartado, así que tras un descarte su lista se
// corre una posición y `offset + limit` se saltaría una oferta. Sin
// descartes, las dos cuentas coinciden.
export function nextSearchOffset(lastPage, allPages) {
  return lastPage.has_more
    ? allPages.reduce((n, page) => n + page.data.length, 0)
    : undefined;
}

export function useJobSearch() {
  const { q, source, location, remoteOnly } = useSearchStore();

  // DT-148 A18-01: sólo viaja lo que el catálogo sirve. `sort` tampoco: el
  // `/v1` ordena por `newest` y era el único valor que no daba 501.
  const params = {
    q: q || undefined,
    source: source || undefined,
    location: location || undefined,
    remote_only: remoteOnly || undefined,
  };

  return useInfiniteQuery({
    queryKey: ["jobs", params],
    queryFn: ({ pageParam = 0 }) =>
      jobsApi.search({ ...params, offset: pageParam, limit: 20 }),
    getNextPageParam: nextSearchOffset,
    initialPageParam: 0,
  });
}
