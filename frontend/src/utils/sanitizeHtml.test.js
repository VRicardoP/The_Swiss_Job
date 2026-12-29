// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { sanitizeHtml } from "./sanitizeHtml";

describe("sanitizeHtml", () => {
  // R-29: con Tailwind, `class` en una oferta ajena basta para tapar la pantalla.
  it("quita `class` del HTML ajeno por defecto", () => {
    expect(sanitizeHtml('<div class="fixed inset-0 z-50">x</div>')).toBe("<div>x</div>");
  });

  it("la conserva para quien genera su propio marcado", () => {
    const html = '<p class="mt-3">x</p>';
    expect(sanitizeHtml(html, { allowedAttr: ["class"] })).toBe(html);
  });
});
