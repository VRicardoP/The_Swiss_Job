// @vitest-environment jsdom
/** #103-#104: «marcar las mostradas» marca lo que se ve, y lo dice. */
import { afterEach, describe, expect, it, vi } from "vitest";

import SelectionToolbar from "./SelectionToolbar";
import { buttonByText, click, render } from "../test/dom";

let view;
afterEach(() => view?.unmount());

function toolbar(props) {
  return render(
    <SelectionToolbar
      shownIds={["a", "b"]}
      total={312}
      selected={new Set()}
      onChange={() => {}}
      onDismiss={() => {}}
      dismissing={false}
      search=""
      onAddSearchToFilters={() => {}}
      {...props}
    />,
  );
}

describe("SelectionToolbar", () => {
  it("marca las mostradas y dice cuántas de cuántas", async () => {
    const onChange = vi.fn();
    view = await toolbar({ onChange });
    expect(view.container.textContent).toContain("(2 of 312)");
    await click(view.container.querySelector('input[type="checkbox"]'));
    expect([...onChange.mock.calls[0][0]]).toEqual(["a", "b"]);
  });

  it("descarta las marcadas y no deja descartar nada sin marcar", async () => {
    const onDismiss = vi.fn();
    view = await toolbar({ onDismiss });
    expect(buttonByText(view.container, "Dismiss selected").disabled).toBe(true);
    await view.unmount();

    view = await toolbar({ onDismiss, selected: new Set(["b"]) });
    await click(buttonByText(view.container, "Dismiss selected"));
    expect(onDismiss).toHaveBeenCalledWith(["b"]);
  });

  it("sólo ofrece añadir a filtros cuando hay búsqueda", async () => {
    view = await toolbar({});
    expect(buttonByText(view.container, "shared filters")).toBeUndefined();
    await view.unmount();
    view = await toolbar({ search: "sales assistant" });
    expect(buttonByText(view.container, "shared filters")).toBeDefined();
  });
});
