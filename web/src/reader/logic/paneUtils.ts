// 阅读器纯工具集合 —— 零 pdfjs-dist/web/pdf_viewer.mjs 依赖（Node 环境 vitest 直测）。
// 收拢：查找计数/大纲颜色/页面尺寸/缩放字号/外链处理、视图状态 resolveReaderView、
// 引用目标分类 citekind、跨任务回程票 tasknav、时间格式化 timefmt。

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
): string | undefined {
    if (!c || c.length < 3) return undefined;
    return `rgb(${c[0]}, ${c[1]}, ${c[2]})`;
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
    | "loading"
    | "pdf"
    | "html"
    | "dom"
    | "files"
    | "empty";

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

// ------------------------------------------------------------ 跨任务回程票

export function curReaderTask(): string | undefined {
    return /^#\/reader\/([A-Za-z0-9_-]+)/.exec(window.location.hash)?.[1];
}

export function fromParamOf(hash: string): string | undefined {
    return /[?&]from=([A-Za-z0-9_-]+)/.exec(hash)?.[1];
}

export function readerHashWithFrom(taskId: string): string {
    const cur = curReaderTask();
    return `#/reader/${taskId}${cur && cur !== taskId ? `?from=${cur}` : ""}`;
}

// ------------------------------------------------------------ 时间格式化

const pad2 = (n: number) => String(n).padStart(2, "0");

export const fmtClock = (at: number) => {
    const d = new Date(at * 1000);
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
};

export const fmtElapsed = (sec: number) => {
    const s = Math.max(0, Math.floor(sec));
    const m = Math.floor(s / 60);
    const h = Math.floor(m / 60);
    return h > 0
        ? `${h}:${pad2(m % 60)}:${pad2(s % 60)}`
        : `${m}:${pad2(s % 60)}`;
};
