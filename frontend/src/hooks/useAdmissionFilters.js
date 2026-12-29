import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { admissionFiltersApi } from "../config/api";

export function useAdmissionFilters() {
  return useQuery({
    queryKey: ["admission-filters"],
    queryFn: () => admissionFiltersApi.list(),
  });
}

export function useAdmissionFilterPreview() {
  return useMutation({
    mutationFn: (pattern) => admissionFiltersApi.preview(pattern),
  });
}

// La lista se declara ENTERA (el servidor calcula qué se añade y qué se quita),
// así que se relee justo antes: `change` recibe los patrones VIGENTES y devuelve
// los nuevos. Partir de la copia en caché borraría lo que otro usuario añadió, y
// si la relectura falla no se declara nada (R-25).
// yagni: queda la carrera entre la relectura y el PUT; la cierra un `If-Match`
// o un alta/baja por patrón en el servidor.
export function useDeclareAdmissionFilters() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (change) => {
      const { filters } = await admissionFiltersApi.list();
      return admissionFiltersApi.declare(change(filters.map((f) => f.pattern)));
    },
    onSuccess: (data) => {
      qc.setQueryData(["admission-filters"], { filters: data.filters });
      // Lo que el filtro retira de lo almacenado se aplica en segundo plano:
      // el feed se refresca solo cuando cambie su versión.
      qc.invalidateQueries({ queryKey: ["match-facets"] });
    },
  });
}
