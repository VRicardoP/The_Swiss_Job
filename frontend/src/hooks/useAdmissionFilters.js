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

// La lista se declara ENTERA (el servidor calcula qué se añade y qué se quita).
export function useDeclareAdmissionFilters() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patterns) => admissionFiltersApi.declare(patterns),
    onSuccess: (data) => {
      qc.setQueryData(["admission-filters"], { filters: data.filters });
      // Lo que el filtro retira de lo almacenado se aplica en segundo plano:
      // el feed se refresca solo cuando cambie su versión.
      qc.invalidateQueries({ queryKey: ["match-facets"] });
    },
  });
}
