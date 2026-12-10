// @vitest-environment jsdom
/** #106: no se añade un filtro compartido sin ver antes qué retira. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { buttonByText, click, render, waitFor } from "../test/dom";

const api = vi.hoisted(() => ({
  list: vi.fn(),
  preview: vi.fn(),
  declare: vi.fn(),
}));
vi.mock("../config/api", () => ({ admissionFiltersApi: api }));

const { default: SharedFilterPreview } = await import("./SharedFilterPreview");

let view;
afterEach(() => view?.unmount());
beforeEach(() => {
  vi.clearAllMocks();
  api.list.mockResolvedValue({ filters: [{ id: "1", pattern: "praktikum" }] });
  api.preview.mockResolvedValue({
    pattern: "sales assistant",
    would_archive: 12,
    kept_by_user_state: 1,
    by_source: { jobs_ch: 12 },
    samples: [{ title: "Sales Assistant", company: "ACME" }],
  });
  api.declare.mockResolvedValue({ added: 1, removed: 0, filters: [] });
});

function mount(pattern, onDone = () => {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SharedFilterPreview pattern={pattern} onDone={onDone} onCancel={() => {}} />
    </QueryClientProvider>,
  );
}

describe("SharedFilterPreview", () => {
  it("enseña lo que retiraría y sólo entonces declara la lista ampliada", async () => {
    const onDone = vi.fn();
    view = await mount("sales assistant", onDone);
    const add = () => buttonByText(view.container, "Add shared filter");
    await waitFor(() => view.container.textContent.includes("Would remove"));
    expect(view.container.textContent).toContain("12");
    expect(view.container.textContent).toContain("Sales Assistant");
    await waitFor(() => !add().disabled);

    await click(add());
    await waitFor(() => onDone.mock.calls.length > 0);
    expect(api.declare).toHaveBeenCalledWith(["praktikum", "sales assistant"]);
  });

  it("rechaza un patrón corto sin preguntar al servidor", async () => {
    view = await mount("dev");
    expect(view.container.querySelector('[role="alert"]').textContent).toContain(
      "at least 4",
    );
    expect(api.preview).not.toHaveBeenCalled();
    expect(buttonByText(view.container, "Add shared filter").disabled).toBe(true);
  });
});
