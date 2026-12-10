// @vitest-environment jsdom
/**
 * A-54 + A-69: un fallo al descargar el .ics se anuncia en la página
 * (`role="alert"`) en vez de con un `alert()` bloqueante.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import WatchlistPage from "./WatchlistPage";
import { buttonByText, click, render, waitFor } from "../test/dom";

const api = vi.hoisted(() => ({
  getResults: vi.fn(),
  downloadIcs: vi.fn(),
}));

vi.mock("../config/api", () => ({
  matchApi: { getResults: api.getResults },
  watchlistApi: {
    downloadIcs: api.downloadIcs,
    setStatus: vi.fn(),
    generateDraft: vi.fn(),
    getDraft: vi.fn(),
  },
}));
vi.mock("../hooks/useMatch", () => ({
  useMatchFacets: () => ({ isSuccess: true }),
}));

const match = {
  id: 1,
  job_hash: "abc",
  job_title: "Primarlehrperson",
  job_company: "Example School",
  school_id: "isz",
  score_final: 80,
  application_status: "detected",
};

let view;
afterEach(() => view?.unmount());

describe("WatchlistPage (interacción)", () => {
  it("un fallo del .ics sale como aviso en la página, no como alert()", async () => {
    api.getResults.mockResolvedValue({ data: [match] });
    api.downloadIcs.mockRejectedValue(new Error("401"));
    const nativeAlert = vi.spyOn(window, "alert").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    view = await render(
      <QueryClientProvider client={client}>
        <WatchlistPage />
      </QueryClientProvider>,
    );
    await waitFor(() => buttonByText(view.container, ".ics"));
    expect(view.container.querySelector('[role="alert"]')).toBeNull();

    await click(buttonByText(view.container, ".ics"));
    await waitFor(() => view.container.querySelector('[role="alert"]'));

    expect(view.container.querySelector('[role="alert"]').textContent).toMatch(
      /could not download the calendar/i,
    );
    expect(nativeAlert).not.toHaveBeenCalled();
  });
});
