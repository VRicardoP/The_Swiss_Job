// @vitest-environment jsdom
/**
 * A-55 + A-69: los chips son botones de conmutación (`aria-pressed`) y el
 * clic llega al manejador. Con `renderToStaticMarkup` esto no se podía probar.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import CategoryTabs from "./CategoryTabs";
import { buttonByText, click, render } from "../test/dom";

const categories = [
  { id: "H", label: "Teaching", count: 3 },
  { id: "otros", label: "Other", count: 1 },
];

let view;
afterEach(() => view?.unmount());

describe("CategoryTabs (interacción)", () => {
  it("anuncia un grupo de botones conmutables, no pestañas", async () => {
    view = await render(
      <CategoryTabs categories={categories} activeId="H" onChange={() => {}} />,
    );
    const { container } = view;

    expect(container.querySelector('[role="group"]')).not.toBeNull();
    expect(container.querySelector('[role="tablist"], [role="tab"]')).toBeNull();
    expect(buttonByText(container, "Teaching").getAttribute("aria-pressed")).toBe("true");
    expect(buttonByText(container, "Other").getAttribute("aria-pressed")).toBe("false");
  });

  it("pulsar un chip lo activa y pulsar el activo lo quita", async () => {
    const onChange = vi.fn();
    view = await render(
      <CategoryTabs categories={categories} activeId="H" onChange={onChange} />,
    );

    await click(buttonByText(view.container, "Other"));
    await click(buttonByText(view.container, "Teaching"));

    expect(onChange.mock.calls).toEqual([["otros"], [null]]);
  });
});
