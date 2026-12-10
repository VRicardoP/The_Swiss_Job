// A-69: utilidades mínimas para tests de INTERACCIÓN en jsdom, sin Testing
// Library. `renderToStaticMarkup` no ejecuta efectos ni manejadores; esto sí.
import { act } from "react";
import { createRoot } from "react-dom/client";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

export async function render(element) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => root.render(element));
  return {
    container,
    unmount: () => act(() => root.unmount()).then(() => container.remove()),
  };
}

export async function click(element) {
  await act(async () => element.click());
}

/** Espera a que `predicate()` sea verdadero dejando correr promesas y efectos. */
export async function waitFor(predicate, { tries = 50 } = {}) {
  for (let i = 0; i < tries; i += 1) {
    if (predicate()) return;
    await act(() => new Promise((resolve) => setTimeout(resolve, 10)));
  }
  throw new Error("waitFor: la condición nunca se cumplió");
}

export function buttonByText(container, text) {
  return [...container.querySelectorAll("button")].find((b) =>
    b.textContent.includes(text),
  );
}
