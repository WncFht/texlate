// 阅读器纯工具集合 —— 零 pdfjs-dist/web/pdf_viewer.mjs 依赖（Node 环境 vitest 直测）。
// 收拢：查找计数/大纲颜色/页面尺寸/缩放字号/外链处理、视图状态 resolveReaderView、
// 引用目标分类 citekind、时间格式化 timefmt。

import type { DualJson, ReaderInfo } from "../../api/client";
import type { DocId } from "./alignment";

// ------------------------------------------------------------ 查找/大纲/文档信息

/** pdfjs PDFFindController 的 FindState 枚举（本地镜像，免拉 pdf_viewer.mjs） */
export const FIND_STATE = {
    found: 0,
    notFound: 1,
    wrapped: 2,
    pending: 3,
} as const;

export interface FindCount {
    current: number;
    total: number;
}

export function findCountText(
    state: number | null,
    count: FindCount | null,
    noneLabel: string,
): string {
    if (state === FIND_STATE.notFound) return noneLabel;
    if (count && count.total > 0) return `${count.current}/${count.total}`;
    return "";
}

export function outlineColor(
    c: ArrayLike<number> | null | undefined,
    opts?: { dark?: boolean },
): string | undefined {
    if (!c || c.length < 3) return undefined;
    const r = c[0]!;
    const g = c[1]!;
    const b = c[2]!;
    if (opts?.dark) {
        const lin = (v: number) => {
            const s = v / 255;
            return s <= 0.03928
                ? s / 12.92
                : Math.pow((s + 0.055) / 1.055, 2.4);
        };
        const lum = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
        // 暗色面板（--panel L≈0.016）上过暗的 PDF 书签色（如默认黑/深蓝）回退至 var(--ink) 保证 ≥4.5:1。
        if (lum < 0.25) return undefined;
    }
    return `rgb(${r}, ${g}, ${b})`;
}

export interface PageSizeInfo {
    width: string;
    height: string;
    unit: string;
    name?: string;
    orientation?: string;
}

export function pageSizeText(
    ps: PageSizeInfo | null | undefined,
    orient: { portrait: string; landscape: string },
): string {
    if (!ps) return "—";
    const dims = `${ps.width} × ${ps.height} ${ps.unit}`;
    const o =
        ps.orientation === "portrait"
            ? orient.portrait
            : ps.orientation === "landscape"
              ? orient.landscape
              : "";
    return [ps.name, dims, o].filter(Boolean).join(" · ");
}

export function fmtDate(d: Date | null | undefined): string {
    return d instanceof Date && !Number.isNaN(d.getTime())
        ? d.toLocaleString()
        : "—";
}

export function annotFileName(taskId: string, side: DocId): string {
    return `${taskId}-${side === "original" ? "en" : "zh"}-annotated.pdf`;
}

export const paneSide = (p: { side?: string }): "en" | "zh" =>
    p.side === "zh" || p.side === "translated" ? "zh" : "en";

export const otherSide = (p: { side?: string }): "en" | "zh" =>
    paneSide(p) === "zh" ? "en" : "zh";

export function zoomToFontPx(z: string): number {
    const m = z.match(/^(\d+(?:\.\d+)?)%$/);
    if (!m) return 15;
    const ratio = Math.min(2, Math.max(0.6, Number(m[1]) / 100));
    return Math.round((12 + ((ratio - 0.6) * 10) / 1.4) * 10) / 10;
}

export function externalLinksBlank(root: ParentNode): void {
    for (const a of root.querySelectorAll<HTMLAnchorElement>(
        'a[href^="http"], a[href^="//"]',
    )) {
        a.target = "_blank";
        a.rel = "noopener noreferrer";
    }
}

// ------------------------------------------------------------ 视图状态判定

export type ReaderViewState =
    "loading" | "pdf" | "html" | "dom" | "files" | "empty";

export function resolveReaderView(
    info: Partial<Pick<ReaderInfo, "view" | "documents">> | null | undefined,
    dual: Pick<DualJson, "chunks"> | null | undefined,
    readerGone = false,
): ReaderViewState {
    if (!info) return readerGone ? "files" : "loading";
    if (info.view === "dom") {
        const hasDoc = !!(
            info.documents?.original?.url || info.documents?.translated?.url
        );
        return hasDoc ? "dom" : "empty";
    }
    if (info.view !== "html") return "pdf";
    if (dual === undefined) return "loading";
    return dual?.chunks?.length ? "html" : "empty";
}

// ------------------------------------------------------------ 引用目标分类

export type CiteKind =
    | "bib"
    | "figure"
    | "table"
    | "equation"
    | "theorem"
    | "section"
    | "other"
    | null;

const LTX_KIND: [RegExp, Exclude<CiteKind, null>][] = [
    [/^ltx_bibitem$|^ltx_bibblock$/, "bib"],
    [/^ltx_equation$|^ltx_eqn/, "equation"],
    [/^ltx_figure$|^ltx_flex_figure$|^ltx_subfloat$/, "figure"],
    [/^ltx_table$/, "table"],
    [/^ltx_theorem/, "theorem"],
    [
        /^ltx_(chapter|section|subsection|subsubsection|paragraph|subparagraph|abstract)/,
        "section",
    ],
];

export function classifyLtxEl(el: Element | null): Exclude<CiteKind, null> {
    for (let cur = el; cur; cur = cur.parentElement) {
        const cls = cur.getAttribute("class") ?? "";
        if (!cls.includes("ltx_")) continue;
        const toks = cls.split(/\s+/);
        for (const [rx, kind] of LTX_KIND)
            if (toks.some((t) => rx.test(t))) return kind;
        if (cur !== el) return "other";
    }
    return "other";
}

export function classifyDestName(name: string): Exclude<CiteKind, null> {
    const n = name.toLowerCase();
    if (/^(cite|bib)\./.test(n) || /^bib$/.test(n)) return "bib";
    if (/^(equation|eq|eqn)[._-]/.test(n) || /(?:^|\.)e\d+$/.test(n))
        return "equation";
    if (
        /^(figure|fig|subfigure|subfig)[._-]/.test(n) ||
        /(?:^|\.)f\d+(?:\.\w+)?$/.test(n)
    )
        return "figure";
    if (/^(table|tab)[._-]/.test(n) || /(?:^|\.)t\d+(?:\.\d+)?$/.test(n))
        return "table";
    if (
        /^(theorem|thm|lemma|lem|prop|proposition|cor|corollary|def|definition|remark|rem)[._-]/.test(
            n,
        )
    )
        return "theorem";
    if (
        /^(chapter|part|section\*?|subsection|subsubsection|paragraph|appendix|abstract)[._-]/.test(
            n,
        ) ||
        /^s(?:x?\d+)(?:\.s{1,3}\d+)*$/.test(n)
    )
        return "section";
    return "other";
}

// ------------------------------------------------------------ 通用基础工具

export const clamp = (v: number, lo: number, hi: number): number =>
    Math.min(Math.max(v, lo), hi);

export const clamp01 = (v: number): number => (v < 0 ? 0 : v > 1 ? 1 : v);

export const isPromise = <T>(v: T | Promise<T>): v is Promise<T> =>
    v != null && typeof (v as Promise<T>).then === "function";

// ------------------------------------------------------------ 时间格式化

export { fmtClock, fmtElapsed } from "../../time";
