// #101: búsqueda en CLIENTE para listas cortas que ya están cargadas enteras
// (guardadas y watchlist, hasta 500). La del feed va al servidor (`q`).
// Misma semántica que la del núcleo: subcadena sin distinguir mayúsculas,
// sobre título (original y en inglés), empresa y ubicación.
const FIELDS = ["job_title", "job_title_en", "job_company", "job_location"];

export function filterMatchesByText(matches, text) {
  const needle = text.trim().toLowerCase();
  if (!needle) return matches;
  return matches.filter((match) =>
    FIELDS.some((field) =>
      String(match[field] ?? "").toLowerCase().includes(needle),
    ),
  );
}
