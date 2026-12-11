// @vitest-environment jsdom
/** #102: descartar desde la búsqueda, sin anidar un botón dentro del enlace. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";

import JobCard from "./JobCard";
import { click, render } from "../test/dom";

let view;
afterEach(() => view?.unmount());

const JOB = { hash: "11111111-2222-3333-4444-555555555555", title: "Data Engineer" };

function card(props) {
  return render(
    <MemoryRouter>
      <JobCard job={JOB} {...props} />
    </MemoryRouter>,
  );
}

describe("JobCard", () => {
  it("descarta por su identidad y el botón no vive dentro del enlace", async () => {
    const onDismiss = vi.fn();
    view = await card({ onDismiss });
    const button = view.container.querySelector("button[aria-label='Dismiss Data Engineer']");
    expect(button).not.toBeNull();
    expect(button.closest("a")).toBeNull();
    await click(button);
    expect(onDismiss).toHaveBeenCalledWith(JOB.hash);
  });

  it("sin `onDismiss` es sólo el enlace, como antes", async () => {
    view = await card({});
    expect(view.container.querySelector("button")).toBeNull();
    expect(view.container.querySelector("a").getAttribute("href")).toBe(`/job/${JOB.hash}`);
  });
});
