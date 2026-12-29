import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import ProfilePage from "./ProfilePage";

/**
 * A-15 (auditoría 2026-11-02): los seis controles de pesos eran inertes —el
 * núcleo no conoce `score_weights`— y su suma bloqueaba «Save profile»: un
 * perfil guardado con pesos que no sumaran ≈1,00 no podía guardar NINGÚN cambio.
 *
 * Control negativo comprobado: devolviendo un `disabled` al botón,
 * el segundo caso falla.
 */

const { PERFIL_CON_PESOS_INVALIDOS, mutacion } = vi.hoisted(() => ({
  PERFIL_CON_PESOS_INVALIDOS: {
    updated_at: "2026-12-09T00:00:00Z",
    title: "Backend Engineer",
    skills: [],
    locations: [],
    remote_pref: "any",
    score_weights: { embedding: 0.2, salary: 0.1 },
    watchlist_schools_enabled: false,
  },
  mutacion: () => ({ mutate: () => {}, isPending: false, isSuccess: false, isError: false }),
}));

vi.mock("../hooks/useProfile", () => ({
  useProfile: () => ({ data: PERFIL_CON_PESOS_INVALIDOS, isLoading: false, error: null }),
  useUpdateProfile: mutacion,
  useUploadCV: mutacion,
  useDeleteCV: mutacion,
}));

vi.mock("../components/ChangePasswordForm", () => ({ default: () => null }));

vi.mock("../hooks/useCvAnalysis", () => ({
  useCvAnalysis: () => ({ active: false, start: () => {}, dismiss: () => {} }),
}));

describe("ProfilePage · pesos retirados (A-15)", () => {
  const html = renderToStaticMarkup(<ProfilePage />);

  it("no pinta los controles de pesos", () => {
    expect(html).not.toContain("Match scoring weights");
    expect(html).not.toContain('type="range"');
  });

  it("deja guardar aunque los pesos guardados no sumen 1,00", () => {
    const apertura = html.match(/<button([^>]*)>(?:(?!<\/button>).)*Save profile/s)[1];
    expect(apertura).not.toMatch(/\sdisabled(=|\s|$)/);
  });
});
