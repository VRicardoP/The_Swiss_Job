// @vitest-environment jsdom
/** R-25: quitar un filtro compartido no puede llevarse los que añadió otro. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { click, render, waitFor } from "../test/dom";

const api = vi.hoisted(() => ({ list: vi.fn(), preview: vi.fn(), declare: vi.fn() }));
vi.mock("../config/api", () => ({ admissionFiltersApi: api }));

const { default: SharedFiltersPanel } = await import("./SharedFiltersPanel");

let view;
afterEach(() => view?.unmount());
beforeEach(async () => {
  vi.clearAllMocks();
  api.list.mockResolvedValue({
    filters: [
      { id: "1", pattern: "praktikum" },
      { id: "2", pattern: "kellner" },
    ],
  });
  api.declare.mockResolvedValue({ filters: [] });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await render(
    <QueryClientProvider client={client}>
      <SharedFiltersPanel />
    </QueryClientProvider>,
  );
  await waitFor(() => removeButton());
});

const removeButton = () =>
  view.container.querySelector('[aria-label="Remove shared filter praktikum"]');

describe("SharedFiltersPanel", () => {
  it("al quitar uno conserva los que otro añadió entretanto", async () => {
    api.list.mockResolvedValue({
      filters: [
        { id: "1", pattern: "praktikum" },
        { id: "2", pattern: "kellner" },
        { id: "3", pattern: "chauffeur" },
      ],
    });
    await click(removeButton());
    await waitFor(() => api.declare.mock.calls.length > 0);
    expect(api.declare).toHaveBeenCalledWith(["kellner", "chauffeur"]);
  });

  it("si no puede releer la lista, avisa y no declara", async () => {
    api.list.mockRejectedValue(new Error("offline"));
    await click(removeButton());
    await waitFor(() => view.container.textContent.includes("Could not update"));
    expect(api.declare).not.toHaveBeenCalled();
  });
});
