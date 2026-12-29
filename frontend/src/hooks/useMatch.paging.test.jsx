// @vitest-environment jsdom
/**
 * R-26: descartar corre la lista del servidor, así que la página en caché hay
 * que volver a pedirla o «Next» (offset + 50) se salta tantas ofertas como se
 * hayan quitado. El respaldo de 3.000 filas NO se repide (A-52).
 */
import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { buttonByText, click, render, waitFor } from "../test/dom";

const server = vi.hoisted(() => ({ gone: new Set(), ids: [] }));
const api = vi.hoisted(() => ({
  getResults: vi.fn(),
  setDismissals: vi.fn(),
  submitFeedback: vi.fn(),
}));
vi.mock("../config/api", () => ({ matchApi: api }));

const { useDismissals, useMatchResults, useSubmitFeedback, LEGACY_FEED_LIMIT } =
  await import("./useMatch");

let view;
afterEach(() => view?.unmount());
beforeEach(() => {
  vi.clearAllMocks();
  server.ids = Array.from({ length: 120 }, (_, i) => `h${i}`);
  server.gone = new Set();
  api.getResults.mockImplementation(async ({ limit, offset }) => {
    const live = server.ids.filter((id) => !server.gone.has(id));
    return {
      data: live.slice(offset, offset + limit).map((id) => ({ job_hash: id })),
      total: live.length,
    };
  });
  api.setDismissals.mockImplementation(async (hashes) => {
    hashes.forEach((id) => server.gone.add(id));
    return { applied: hashes };
  });
  api.submitFeedback.mockImplementation(async (id) => server.gone.add(id));
});

function Harness({ limit }) {
  const [offset, setOffset] = useState(0);
  const { data } = useMatchResults(limit, offset, "H", true, "");
  const dismissals = useDismissals();
  const feedback = useSubmitFeedback();
  return (
    <>
      <output>{(data?.data ?? []).map((m) => m.job_hash).join(",")}</output>
      <button
        onClick={() =>
          dismissals.mutate({ jobHashes: ["h0", "h1", "h2"], action: "dismiss" })
        }
      >
        dismiss
      </button>
      <button
        onClick={() => feedback.mutate({ jobHash: "h0", feedback: "thumbs_down" })}
      >
        down
      </button>
      <button onClick={() => setOffset(offset + 50)}>next</button>
    </>
  );
}

const shown = () => view.container.querySelector("output").textContent.split(",");

async function mount(limit) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 120_000 } },
  });
  view = await render(
    <QueryClientProvider client={client}>
      <Harness limit={limit} />
    </QueryClientProvider>,
  );
  await waitFor(() => shown()[0] === "h0");
}

describe("paginación tras quitar ofertas (R-26)", () => {
  it.each([
    ["dismiss", 3],
    ["down", 1],
  ])("«%s» rellena la página y la siguiente no se salta ninguna", async (action, removed) => {
    await mount(50);
    await click(buttonByText(view.container, action));
    await waitFor(() => shown().length === 50 && shown()[0] === `h${removed}`);
    const last = Number(shown().at(-1).slice(1));

    await click(buttonByText(view.container, "next"));
    await waitFor(() => shown()[0] !== `h${removed}` && shown()[0] !== "");
    expect(shown()[0]).toBe(`h${last + 1}`);
  });

  it("en el respaldo de 3.000 filas quita la oferta sin repetir el recorrido", async () => {
    await mount(LEGACY_FEED_LIMIT);
    await click(buttonByText(view.container, "dismiss"));
    await waitFor(() => shown()[0] === "h3");
    expect(api.getResults).toHaveBeenCalledTimes(1);
  });
});
