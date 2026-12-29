// @vitest-environment jsdom
/** R-27: teclear en el buscador no puede desmontarlo mientras cargan las facetas. */
import { act } from "react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { buttonByText, click, render, waitFor } from "../test/dom";

const api = vi.hoisted(() => ({ getFacets: vi.fn(), getResults: vi.fn() }));
vi.mock("../config/api", () => ({
  matchApi: api,
  profileApi: { getProfile: async () => ({ has_cv_embedding: true }) },
  admissionFiltersApi: {},
}));

const { default: MatchPage } = await import("./MatchPage");

const facets = (total) => ({
  total,
  top_score: 90,
  strong_count: 1,
  watchlist_count: 0,
  categories: [
    { id: "H", label: "Teaching", count: total },
    { id: "A", label: "Software", count: total },
  ],
});
const page = (title) => ({
  data: [{ id: title, job_hash: title, job_title: title, score_final: 80, matching_skills: [], missing_skills: [] }],
  total: 1,
});

let view;
afterEach(() => view?.unmount());
beforeEach(async () => {
  vi.clearAllMocks();
  api.getFacets.mockResolvedValue(facets(3));
  api.getResults.mockResolvedValue(page("Lehrperson"));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <MatchPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await waitFor(() => input());
});

const input = () => view.container.querySelector('input[type="search"]');

async function type(text) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(
      input(),
      text,
    );
    input().dispatchEvent(new Event("input", { bubbles: true }));
  });
}

describe("MatchPage · búsqueda (R-27)", () => {
  it("conserva el campo y su foco mientras cargan las facetas nuevas", async () => {
    const before = input();
    before.focus();
    api.getFacets.mockReturnValue(new Promise(() => {}));

    await type("lehrer");
    await waitFor(() => api.getFacets.mock.calls.some(([p]) => p.q === "lehrer"));

    expect(input()).toBe(before);
    expect(document.activeElement).toBe(before);
    expect(view.container.textContent).toContain("Total matches");
  });

  it("no enseña las ofertas de otra categoría mientras carga la elegida", async () => {
    await click(buttonByText(view.container, "Teaching"));
    await waitFor(() => view.container.textContent.includes("Lehrperson"));
    api.getResults.mockReturnValue(new Promise(() => {}));

    await click(buttonByText(view.container, "Software"));
    expect(view.container.textContent).not.toContain("Lehrperson");
  });

  it("no afirma «sin resultados» de una búsqueda que aún no ha contestado", async () => {
    api.getFacets.mockResolvedValue(facets(0));
    api.getResults.mockResolvedValue({ data: [], total: 0 });
    await type("zzz");
    await waitFor(() => view.container.textContent.includes("No matches for “zzz”"));

    api.getFacets.mockReturnValue(new Promise(() => {}));
    await type("lehrer");
    await waitFor(() => api.getFacets.mock.calls.some(([p]) => p.q === "lehrer"));
    expect(view.container.textContent).not.toContain("No matches for “lehrer”");
  });
});
