import { describe, expect, it } from "vitest";
import { filterMatchesByText } from "./matchText";

const MATCHES = [
  { id: 1, job_title: "Verkaufsassistent", job_title_en: "Sales Assistant", job_company: "Migros", job_location: "Bern" },
  { id: 2, job_title: "Lehrperson Primar", job_title_en: null, job_company: "Schule Zürich", job_location: "Zürich" },
  { id: 3, job_title: "Data Engineer", job_company: null, job_location: undefined },
];

const ids = (list) => list.map((m) => m.id);

describe("filterMatchesByText", () => {
  it("sin texto devuelve la misma lista", () => {
    expect(filterMatchesByText(MATCHES, "  ")).toBe(MATCHES);
  });

  it("busca en el título traducido, la empresa y la ubicación, sin mayúsculas", () => {
    expect(ids(filterMatchesByText(MATCHES, "sales"))).toEqual([1]);
    expect(ids(filterMatchesByText(MATCHES, "SCHULE"))).toEqual([2]);
    expect(ids(filterMatchesByText(MATCHES, "zürich"))).toEqual([2]);
  });

  it("los campos ausentes no casan con «null» ni «undefined»", () => {
    expect(ids(filterMatchesByText(MATCHES, "null"))).toEqual([]);
    expect(ids(filterMatchesByText(MATCHES, "undefined"))).toEqual([]);
  });
});
