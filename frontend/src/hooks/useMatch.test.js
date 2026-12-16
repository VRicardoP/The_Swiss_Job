import { describe, expect, it } from "vitest";
import {
  conFeedbackAplicado,
  conTraducciones,
  sinDescartadas,
  sinDescartadasDeBusqueda,
} from "./useMatch";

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

describe("sinDescartadasDeBusqueda (#102)", () => {
  const paginas = () => ({
    pageParams: [0, 2],
    pages: [
      { data: [{ hash: "a" }, { hash: "b" }], total: 4, offset: 0, limit: 2 },
      { data: [{ hash: "c" }, { hash: "d" }], total: 4, offset: 2, limit: 2 },
    ],
  });

  it("saca la descartada de cualquier página y descuenta el total en todas", () => {
    const nueva = sinDescartadasDeBusqueda(paginas(), ["c"]);
    expect(nueva.pages.flatMap((p) => p.data.map((j) => j.hash))).toEqual([
      "a",
      "b",
      "d",
    ]);
    expect(nueva.pages.map((p) => p.total)).toEqual([3, 3]);
    expect(nueva.pageParams).toEqual([0, 2]);
  });

  it("devuelve el mismo objeto si no había nada que quitar o no hay caché", () => {
    const original = paginas();
    expect(sinDescartadasDeBusqueda(original, ["zz"])).toBe(original);
    expect(sinDescartadasDeBusqueda(undefined, ["a"])).toBeUndefined();
  });
});

describe("conTraducciones", () => {
  const page = {
    total: 3,
    data: [
      { job_hash: "a", job_title: "Lehrer", job_title_en: null },
      { job_hash: "b", job_title: "Engineer", job_title_en: null },
      { job_hash: "c", job_title: "Koch", job_title_en: null },
    ],
  };

  it("pone el título traducido y deja el resto", () => {
    const out = conTraducciones(page, { a: "Teacher", b: null });
    expect(out.data.map((m) => m.job_title_en)).toEqual(["Teacher", null, null]);
    expect(out.total).toBe(3);
  });

  it("no muestra una traducción idéntica y conserva la identidad", () => {
    expect(conTraducciones(page, { b: "Engineer" })).toBe(page);
    expect(conTraducciones(undefined, { a: "Teacher" })).toBeUndefined();
  });
});
