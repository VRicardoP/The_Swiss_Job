import { describe, expect, it } from "vitest";
import { conFeedbackAplicado, sinDescartadas } from "./useMatch";

const pagina = () => ({
  data: [
    { job_hash: "a", feedback: null },
    { job_hash: "b", feedback: null },
  ],
  total: 2,
});

describe("conFeedbackAplicado (A-52)", () => {
  it("un pulgar abajo saca la oferta y descuenta el total", () => {
    const nueva = conFeedbackAplicado(pagina(), "a", "thumbs_down");
    expect(nueva.data.map((m) => m.job_hash)).toEqual(["b"]);
    expect(nueva.total).toBe(1);
  });

  it("un pulgar arriba sólo marca la fila tocada", () => {
    const nueva = conFeedbackAplicado(pagina(), "b", "thumbs_up");
    expect(nueva.data).toEqual([
      { job_hash: "a", feedback: null },
      { job_hash: "b", feedback: "thumbs_up" },
    ]);
    expect(nueva.total).toBe(2);
  });

  it("borrar el feedback lo deja a null", () => {
    const marcada = { data: [{ job_hash: "a", feedback: "thumbs_up" }], total: 1 };
    expect(conFeedbackAplicado(marcada, "a", null).data[0].feedback).toBeNull();
  });

  it("una página que no contiene la oferta queda intacta", () => {
    const original = pagina();
    expect(conFeedbackAplicado(original, "zzz", "thumbs_down")).toBe(original);
    expect(conFeedbackAplicado(undefined, "a", "thumbs_up")).toBeUndefined();
  });
});

describe("sinDescartadas (#102-#104)", () => {
  it("saca las descartadas y descuenta el total", () => {
    const nueva = sinDescartadas(pagina(), ["a", "zz"]);
    expect(nueva.data.map((m) => m.job_hash)).toEqual(["b"]);
    expect(nueva.total).toBe(1);
  });

  it("sin coincidencias devuelve la misma página", () => {
    const original = pagina();
    expect(sinDescartadas(original, ["zz"])).toBe(original);
  });
});
