// citations —— canonCiteKey / createBibIndex 与 pdfDestIndex.destPointOf 测试。
import { describe, expect, it } from "vitest";
import { canonCiteKey, createBibIndex } from "../reader/cite/citations";
import { destPointOf } from "../reader/pdf/pdfDestIndex";

const ref = { num: 7, gen: 0 };

describe("destPointOf (pdfDestIndex)", () => {
    it("XYZ：[ref,XYZ,left,top,zoom] → x=left y=top", () => {
        expect(destPointOf([ref, { name: "XYZ" }, 42, 700, null])).toEqual({
            ref,
            x: 42,
            y: 700,
        });
        expect(destPointOf([ref, { name: "XYZ" }, 42, null, 1])).toEqual({
            ref,
            x: 42,
            y: null,
        });
    });
    it("FitH/FitBH：[ref,fit,top] → y=top x=null", () => {
        expect(destPointOf([ref, { name: "FitH" }, 655])).toEqual({
            ref,
            x: null,
            y: 655,
        });
        expect(destPointOf([ref, { name: "FitBH" }, 640.5])).toEqual({
            ref,
            x: null,
            y: 640.5,
        });
    });
    it("FitR：[ref,fit,l,b,r,t] → y=top（5 号槽；4 号是 right 横坐标）", () => {
        expect(destPointOf([ref, { name: "FitR" }, 50, 100, 540, 700])).toEqual(
            { ref, x: null, y: 700 },
        );
    });
    it("整页型 Fit/FitV/FitB 与畸形输入 → y=null / null", () => {
        expect(destPointOf([ref, { name: "Fit" }])).toEqual({
            ref,
            x: null,
            y: null,
        });
        expect(destPointOf(null)).toBeNull();
        expect(destPointOf([])).toBeNull();
        expect(destPointOf([ref])).toBeNull();
        expect(destPointOf([ref, { name: "FitH" }, "x"])).toEqual({
            ref,
            x: null,
            y: null,
        });
    });
});

describe("canonCiteKey & createBibIndex", () => {
    it("strips cite. / cite.0@ / bib. and decodes TeX ^^xx UTF-8", () => {
        expect(canonCiteKey("cite.vaswani2017")).toBe("vaswani2017");
        expect(canonCiteKey("cite.0@tau3banking")).toBe("tau3banking");
        expect(canonCiteKey("bib.bib20")).toBe("bib20");
        expect(canonCiteKey("cite.jastrz^^c4^^99bski2018on")).toBe(
            "jastrzębski2018on",
        );
    });

    it("indexes bib.json entries with exact, canon, and casefold lookup + 1-based order", () => {
        const idx = createBibIndex({
            v: 1,
            source: "bbl",
            has_bib_src: false,
            entries: [
                {
                    key: "Alpha2024",
                    label: "[1]",
                    text: "Alpha paper.",
                    arxivId: "2401.00001",
                },
                {
                    key: "jastrzębski2018on",
                    label: "[2]",
                    text: "Jastrzebski paper.",
                },
            ],
        });
        expect(idx.size).toBe(2);
        expect(idx.lookup("Alpha2024")?.order).toBe(1);
        expect(idx.lookup("cite.0@alpha2024")?.key).toBe("Alpha2024");
        expect(idx.lookup("bib.Alpha2024")?.key).toBe("Alpha2024");
        expect(idx.lookup("cite.jastrz^^c4^^99bski2018on")?.order).toBe(2);
        expect(idx.lookup("missing")).toBeUndefined();
    });
});
