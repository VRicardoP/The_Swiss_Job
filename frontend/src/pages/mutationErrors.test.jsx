// @vitest-environment jsdom
/** R-29: una acción que falla lo dice, en vez de no hacer nada en silencio. */
import process from "node:process";
import { act } from "react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { buttonByText, click, render, waitFor } from "../test/dom";

const searches = vi.hoisted(() => ({}));
const analytics = vi.hoisted(() => ({}));
const notifications = vi.hoisted(() => ({}));
vi.mock("../config/api", () => ({
  searchesApi: searches,
  analyticsApi: analytics,
  notificationsApi: notifications,
  admissionFiltersApi: {},
}));

const { default: SavedSearchesPage } = await import("./SavedSearchesPage");
const { default: FiltersPage } = await import("./FiltersPage");
const { default: NotificationBell } = await import("../components/NotificationBell");

const boom = () => Promise.reject(new Error("boom"));
const unhandled = vi.fn();
let view;

beforeEach(() => {
  unhandled.mockClear();
  process.on("unhandledRejection", unhandled);
  Object.assign(searches, {
    list: async () => ({
      data: [{ id: "s1", name: "Teacher", is_active: true, notify_frequency: "daily" }],
    }),
    run: boom,
    update: boom,
    remove: boom,
  });
  Object.assign(analytics, {
    listSuggestions: async () => ({ data: [] }),
    listFilters: async () => ({
      data: [{ id: "f1", pattern: "java", filter_type: "title_contains" }],
    }),
    analyze: boom,
    deleteFilter: boom,
  });
  Object.assign(notifications, { list: boom });
});
afterEach(async () => {
  process.off("unhandledRejection", unhandled);
  await view?.unmount();
});

async function mount(element) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{element}</MemoryRouter>
    </QueryClientProvider>,
  );
}
const byLabel = (label) => view.container.querySelector(`[aria-label="${label}"]`);
const alertSays = (text) =>
  [...view.container.querySelectorAll('[role="alert"]')].some((node) =>
    node.textContent.includes(text),
  );

describe("errores de las acciones (R-29)", () => {
  it("«Run now» avisa y no deja una promesa rechazada sin capturar", async () => {
    await mount(<SavedSearchesPage />);
    await waitFor(() => buttonByText(view.container, "Run now"));
    await click(buttonByText(view.container, "Run now"));
    await waitFor(() => alertSays("boom"));
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(unhandled).not.toHaveBeenCalled();
  });

  it.each(["Pause", "Delete saved search"])("búsquedas guardadas: «%s»", async (label) => {
    await mount(<SavedSearchesPage />);
    await waitFor(() => byLabel(label));
    await click(byLabel(label));
    await waitFor(() => alertSays("boom"));
  });

  it("filtros: analizar", async () => {
    await mount(<FiltersPage />);
    await click(buttonByText(view.container, "Analyse rejected"));
    await waitFor(() => alertSays("boom"));
  });

  it("filtros: borrar", async () => {
    await mount(<FiltersPage />);
    await click(buttonByText(view.container, "Active filters"));
    await waitFor(() => byLabel("Delete filter"));
    await click(byLabel("Delete filter"));
    await waitFor(() => alertSays("boom"));
  });

  it("campana: el fallo va en inglés y el panel no se anuncia como menú", async () => {
    await mount(<NotificationBell />);
    await click(byLabel("Notifications"));
    await waitFor(() => alertSays("Could not load notifications"));
    expect(view.container.querySelector('[role="menu"], [aria-haspopup]')).toBeNull();
  });
});
