/**
 * PDF 窗格对外句柄契约、DOM 几何计算、段落高亮/闪烁反馈、快捷键检视与串行导航队列。
 */

import { createEffect, onCleanup } from "solid-js";
import { colOf, COL_X_SPLIT, type DocId, type Pos } from "../logic/alignment";
import { capturePos, type NavJumpSource, type PaneLike } from "../logic/sync";
import { classifyDestName } from "../logic/paneUtils";
import {
    destPointOf,
    type BibEntry,
    type CiteIndex,
    type PdfDocLike,
    type RefMeta,
} from "../cite/citations";
import { pdfCiteDests } from "../cite/usages";
import type { PdfDestIndex } from "./pdfDestIndex";
import type { PdfSession } from "./pdfSession";
import type { PdfSentOverlay } from "./pdfSentOverlay";
import type { KeptRef, TaskSnapshot } from "../../api/client";

// ================================================================ 契约类型

export type PdfPageDivOf = (page: number) => HTMLElement | undefined;

export interface LinkServiceLike {
    goToDestination(dest: unknown): Promise<void>;
    _ignoreDestinationZoom?: boolean;
}

export interface PaneHandle extends PaneLike {
    readonly session: PdfSession | null;
    readonly sentOverlay?: PdfSentOverlay;
    readonly destIndex?: PdfDestIndex;
    numPages(): number;
    pageNumber(): number;
    gotoPage(n: number): void;
    setScaleValue(v: string): void;
    setScale(v: number): void;
    capture(): Pos;
    jump(pos: Pos, viewportFrac?: number): void;
    scrollTopFor(pos: Pos): number | null;
    syncLayout?(targetPos?: Pos, scaleOverride?: string): boolean;
    openFind?(query?: string): void;
    goToDest?(dest: unknown, source?: NavJumpSource): void;
    mirrorDest?(dest: unknown): Promise<{ pre: Pos; post: Pos } | null>;
    resolveDestPos?(dest: unknown): Promise<Pos | null>;
    dests?(): ReadonlySet<string>;
    escOpen?(layer: string): boolean;
    escClose?(layer: string): void;
    pdfjsState?(): { armed: boolean; selected: boolean };
    seqPage?(seq: number): number | null;
    posAtPoint?(x: number, y: number): Pos | null;
    flashAtPos?(pos: Pos): HTMLElement[];
    flashDest?(dest: unknown): void;
    destHotAt?(
        x: number,
        y: number,
    ): { dest: string; els: HTMLElement[] } | null;
    destAtPoint?(
        x: number,
        y: number,
        tol?: number,
        opts?: { kinds?: ReadonlySet<string>; maxDx?: number },
    ): string | null;
    openUsagesFor?(
        target: Element | string | null,
        anchor: Element | null,
        at?: Pick<DOMRect, "left" | "right" | "top" | "bottom">,
    ): boolean;
    inspectAt?(x: number, y: number): boolean;
    inspectDestAt?(x: number, y: number): { dest: unknown } | null;
    /** 按需预热全文档 dest 点（⌘-Inspect 武装时由 commandBus 调用） */
    armInspect?(): void;
}

export interface PdfPaneProps {
    url: string;
    side: DocId;
    active?: boolean;
    visible?: boolean;
    dividerDragging?: boolean;
    hasSentmap?: boolean;
    takeTargetPos?: () => Pos | undefined;
    /** 当前缩放值（例如 "page-width"、"page-fit"、"150%"），由 syncLayout 统一落地 */
    scaleValue?: string;
    onZoom?(zoom: string): void;
    currentArxivId?: string | null;
    citeIndex?: CiteIndex;
    citeMeta?(key: string): RefMeta | undefined;
    citeKept?(key: string): boolean;
    onToggleKeep?(key: string, payload: KeptRef): void;
    onTranslateRef?(entry: BibEntry): void | Promise<unknown>;
    refStatusOf?(arxivId: string): TaskSnapshot | undefined;
    onReady?(h: PaneHandle): void;
    onDispose?(h: PaneHandle): void;
    onPageChange?(page: number, numPages: number): void;
    onActivate?(): void;
    onScroll?(): void;
    onNavBegin?(): void;
    onDestJump?(
        dest: unknown,
        pre: Pos,
        post: Pos,
        source?: NavJumpSource,
    ): void;
    onDocTitle?(title: string): void;
    onSettled?(): void;
    onReload?(): void;
}

// ================================================================ DOM 纯工具

export const destOf = (a: Element): string | null => {
    const href = a.getAttribute("href") ?? "";
    if (!href.startsWith("#")) return null;
    const h = href.slice(1);
    try {
        return decodeURIComponent(h);
    } catch {
        try {
            return unescape(h);
        } catch {
            return h;
        }
    }
};

export const citeAnchorOf = (t: EventTarget | null): Element | null =>
    (t as Element | null)?.closest?.("section.linkAnnotation a[href^='#']") ??
    null;

export const anchorTextOf = (a: Element | null): string => {
    if (!a?.isConnected) return "";
    const r = a.getBoundingClientRect();
    if (!r.width || !r.height) return "";
    const page = a.closest("[data-page-number]");
    if (!page) return "";
    const rng = a.ownerDocument.createRange();
    const out: string[] = [];
    for (const span of page.querySelectorAll(".textLayer span")) {
        const s = span.getBoundingClientRect();
        const overlap =
            s.bottom > r.top + 1 &&
            s.top < r.bottom - 1 &&
            s.right > r.left &&
            s.left < r.right;
        if (!overlap) continue;
        const tn = span.firstChild;
        if (!tn || tn.nodeType !== 3) continue;
        const text = tn.textContent ?? "";
        let lo = -1;
        let hi = -1;
        for (let i = 0; i < text.length; i++) {
            rng.setStart(tn, i);
            rng.setEnd(tn, i + 1);
            const cr = rng.getBoundingClientRect();
            const hit =
                cr.right > r.left &&
                cr.left < r.right &&
                cr.bottom > r.top &&
                cr.top < r.bottom;
            if (hit) {
                if (lo < 0) lo = i;
                hi = i;
            } else if (lo >= 0 && cr.left > r.right) break;
        }
        if (lo >= 0) {
            let seg = text.slice(lo, hi + 1);
            const before = text.slice(Math.max(0, lo - 16), lo);
            const m =
                /(?:Fig(?:ure)?s?|Tab(?:le)?|Eq(?:n|uation)?s?|Theorems?|Thm|Lemmas?|图|表|式|定理|命题|引理|推论)\.?\s*$/.exec(
                    before,
                );
            if (m) seg = m[0] + seg;
            out.push(seg);
        }
    }
    return out.join(" ").replace(/\s+/g, " ").trim();
};

export const bandElsAt = (pageDiv: PdfPageDivOf, pos: Pos): HTMLElement[] => {
    const div = pageDiv(pos.page);
    if (!div) return [];
    const y = pos.fraction * div.offsetHeight;
    const band = [
        ...div.querySelectorAll<HTMLElement>(".textLayer span"),
    ].filter((sp) => sp.offsetTop <= y && y < sp.offsetTop + sp.offsetHeight);
    const wantCol = colOf(pos) === 1;
    const els =
        pos.x == null
            ? band
            : band.filter(
                  (sp) =>
                      (sp.offsetLeft + sp.offsetWidth / 2) / div.offsetWidth >=
                          COL_X_SPLIT ===
                      wantCol,
              );
    if (els.length) return els;
    if (pos.x != null && band.length) return band;
    return [];
};

export const bandElsNear = (
    pageDiv: PdfPageDivOf,
    page: number,
    frac: number,
    fx?: number,
): HTMLElement[] => {
    for (const d of [0, 0.008, -0.008, 0.016, -0.016]) {
        const els = bandElsAt(pageDiv, {
            page,
            fraction: Math.min(Math.max(frac + d, 0), 1),
            x: fx,
        });
        if (els.length) return els;
    }
    return [];
};

export const destLineText = (
    pageDiv: PdfPageDivOf,
    page: number,
    frac: number,
    fx?: number,
) =>
    bandElsNear(pageDiv, page, frac, fx)
        .map((e) => e.textContent ?? "")
        .join("")
        .replace(/\s+/g, " ")
        .trim();

export const attachWheelForward = (
    paneEl: HTMLElement,
    containerOf: () => HTMLElement | undefined,
): (() => void) => {
    const onWheel = (e: WheelEvent) => {
        if (e.defaultPrevented || e.ctrlKey || e.metaKey) return;
        const container = containerOf();
        if (!container) return;
        let node = e.target as Element | null;
        if (!node || container.contains(node)) return;
        while (node && node !== paneEl) {
            if (node instanceof HTMLElement) {
                const oy = getComputedStyle(node).overflowY;
                if (
                    (oy === "auto" || oy === "scroll") &&
                    node.scrollHeight > node.clientHeight + 1
                ) {
                    const room = node.scrollHeight - node.clientHeight;
                    if (
                        (e.deltaY > 0 && node.scrollTop < room - 1) ||
                        (e.deltaY < 0 && node.scrollTop > 1)
                    )
                        return;
                }
            }
            node = node.parentElement;
        }
        const k = e.deltaMode === 1 ? 16 : 1;
        container.scrollTop += e.deltaY * k;
        container.scrollLeft += e.deltaX * k;
    };
    paneEl.addEventListener("wheel", onWheel, { passive: true });
    return () => paneEl.removeEventListener("wheel", onWheel);
};

// ================================================================ 目标落点闪烁（供 #fig/#sec/#cite 导航与坐标兜底）

/** 将显式 PDF 目标数组（支持间接引用对象与 0-based 页码）解析为源 PDF 归一化 Pos */
export async function resolveExplicitDestPos(
    doc: PdfDocLike,
    dest: unknown[],
    nullYFrac = 0,
): Promise<Pos | null> {
    const pt = destPointOf(dest);
    if (!pt) return null;
    try {
        const pnum =
            typeof pt.ref === "number"
                ? pt.ref + 1
                : (await doc.getPageIndex(pt.ref)) + 1;
        if (!Number.isFinite(pnum) || pnum < 1) return null;
        const pg = await doc.getPage(pnum);
        const view = (pg as unknown as { view?: number[] }).view;
        const vp = pg.getViewport({ scale: 1 });
        // 优先走 pdf.js 视口变换以正确处理 /Rotate 旋转页；无该方法时回退未旋转 view 盒
        if (vp.convertToViewportPoint && vp.width > 0 && vp.height > 0) {
            if (pt.x == null && pt.y == null) {
                return { page: pnum, fraction: nullYFrac, x: undefined };
            }
            const rx = pt.x ?? view?.[0] ?? 0;
            const ry = pt.y ?? view?.[3] ?? vp.height;
            const [vx, vy] = vp.convertToViewportPoint(rx, ry);
            return {
                page: pnum,
                fraction:
                    pt.y == null
                        ? nullYFrac
                        : Math.min(Math.max(vy / vp.height, 0), 1),
                x:
                    pt.x == null
                        ? undefined
                        : Math.min(Math.max(vx / vp.width, 0), 1),
            };
        }
        const h = view && view.length >= 4 ? view[3]! - view[1]! : vp.height;
        const w = view && view.length >= 4 ? view[2]! - view[0]! : vp.width;
        if (!(h > 0)) return null;
        const x0 = view?.[0] ?? 0;
        const y0 = view?.[1] ?? 0;
        return {
            page: pnum,
            fraction:
                pt.y == null
                    ? nullYFrac
                    : Math.min(Math.max(1 - (pt.y - y0) / h, 0), 1),
            x:
                pt.x == null || !(w > 0)
                    ? undefined
                    : Math.min(Math.max((pt.x - x0) / w, 0), 1),
        };
    } catch {
        return null;
    }
}

export interface DestFlash {
    flashAtPos(pos: Pos): HTMLElement[];
    flashDest(dest: unknown): void;
}

export const createDestFlash = (deps: {
    pageDiv: PdfPageDivOf;
    destIndex: PdfDestIndex;
    pdfDoc(): PdfDocLike | null;
}): DestFlash => {
    let saFlashEls: HTMLElement[] = [];
    let saFlashTimer = 0;
    const pendingTimers = new Set<number>();
    let disposed = false;

    const schedule = (fn: () => void, ms: number) => {
        if (disposed) return;
        const id = window.setTimeout(() => {
            pendingTimers.delete(id);
            if (!disposed) fn();
        }, ms);
        pendingTimers.add(id);
    };

    const saFlash = (els: HTMLElement[]) => {
        for (const el of saFlashEls) el.classList.remove("sa-flash");
        window.clearTimeout(saFlashTimer);
        saFlashEls = els;
        for (const el of els) el.classList.add("sa-flash");
        saFlashTimer = window.setTimeout(() => {
            for (const el of els) el.classList.remove("sa-flash");
            saFlashEls = [];
        }, 1400);
    };

    const flashAtPos = (pos: Pos): HTMLElement[] => {
        const els = bandElsAt(deps.pageDiv, pos);
        if (els.length) saFlash(els);
        return els;
    };

    const landingFlash = (pos: Pos, attempt = 0): void => {
        if (disposed) return;
        if (flashAtPos(pos).length) return;
        if (attempt < 2) schedule(() => landingFlash(pos, attempt + 1), 200);
    };

    const flashDest = async (dest: unknown): Promise<void> => {
        let pos: Pos | null = null;
        if (typeof dest === "string") {
            const pt = await deps.destIndex.resolveDest(dest);
            if (pt) {
                pos = {
                    page: pt.page,
                    fraction: pt.frac,
                    x: pt.fx ?? undefined,
                };
            }
        } else if (Array.isArray(dest)) {
            const d = deps.pdfDoc();
            if (d) pos = await resolveExplicitDestPos(d, dest, 0.5);
        }
        if (pos && !disposed) schedule(() => landingFlash(pos!), 180);
    };

    onCleanup(() => {
        disposed = true;
        window.clearTimeout(saFlashTimer);
        for (const id of pendingTimers) window.clearTimeout(id);
        pendingTimers.clear();
        for (const el of saFlashEls) el.classList.remove("sa-flash");
        saFlashEls = [];
    });

    return {
        flashAtPos,
        flashDest: (dest) => void flashDest(dest),
    };
};

// ================================================================ ⌘-Inspect

export interface PdfInspect {
    destAtPoint(
        x: number,
        y: number,
        tol?: number,
        opts?: { kinds?: ReadonlySet<string>; maxDx?: number },
    ): string | null;
    inspectAt(x: number, y: number): boolean;
    inspectDestAt(x: number, y: number): { dest: unknown } | null;
    destHotAt(
        x: number,
        y: number,
    ): { dest: string; els: HTMLElement[] } | null;
    armInspect(): void;
}

const INSPECT_TEXT_TOL = 0.02;
const INSPECT_TEXT_FLOAT_TOL = 0.045;
const INSPECT_FLOAT_TOL = 0.09;
const INSPECT_FLOAT_KINDS = new Set(["figure", "table", "equation"]);

export const createPdfInspect = (deps: {
    container(): HTMLElement | undefined;
    destIndex: PdfDestIndex;
    pageDiv: PdfPageDivOf;
    openCard(a: Element): void;
    openUsagesFor(
        target: Element | string | null,
        anchor: Element | null,
        at?: Pick<DOMRect, "left" | "right" | "top" | "bottom">,
    ): boolean;
}): PdfInspect => {
    const destAtPoint = (
        x: number,
        y: number,
        tol = 0.4,
        opts?: { kinds?: ReadonlySet<string>; maxDx?: number },
    ): string | null => {
        // 按需触发全词表解析（首次 Inspect 探测时懒启动）
        void deps.destIndex.ensureAllDestPoints();
        const c = deps.container();
        if (!c) return null;
        const pg = c.ownerDocument
            .elementFromPoint(x, y)
            ?.closest<HTMLElement>("[data-page-number]");
        if (!pg || !c.contains(pg)) return null;
        const page = Number(pg.getAttribute("data-page-number"));
        if (!Number.isFinite(page)) return null;
        const r = pg.getBoundingClientRect();
        if (r.height <= 0 || r.width <= 0) return null;
        const fy = (y - r.top) / r.height;
        const fx = (x - r.left) / r.width;
        let bestAny: { score: number; name: string } | null = null;
        let bestHit: { score: number; name: string } | null = null;
        for (const d of deps.destIndex.destPos.get(page) ?? []) {
            const kind = classifyDestName(d.name);
            if (kind === "other") continue;
            if (opts?.kinds && !opts.kinds.has(kind)) continue;
            const dy = Math.abs(d.frac - fy);
            if (dy > tol) continue;
            if (
                opts?.maxDx != null &&
                d.fx != null &&
                Math.abs(d.fx - fx) > opts.maxDx
            )
                continue;
            const score =
                dy +
                (d.fx != null ? Math.min(Math.abs(d.fx - fx), 1) * 0.25 : 0);
            if (!bestAny || score < bestAny.score)
                bestAny = { score, name: d.name };
            if (deps.destIndex.destSites.get(d.name)?.length)
                if (!bestHit || score < bestHit.score)
                    bestHit = { score, name: d.name };
        }
        return (bestHit ?? bestAny)?.name ?? null;
    };

    const inspectDestName = (
        x: number,
        y: number,
        t: Element | null,
    ): string | null => {
        const onText = t?.closest?.(".textLayer span") != null;
        if (onText)
            return (
                destAtPoint(x, y, INSPECT_TEXT_TOL) ??
                destAtPoint(x, y, INSPECT_TEXT_FLOAT_TOL, {
                    kinds: INSPECT_FLOAT_KINDS,
                })
            );
        return destAtPoint(x, y, INSPECT_FLOAT_TOL, {
            kinds: INSPECT_FLOAT_KINDS,
            maxDx: 0.45,
        });
    };

    return {
        destAtPoint,
        armInspect() {
            void deps.destIndex.ensureAllDestPoints();
        },
        inspectAt(x, y) {
            const c = deps.container();
            if (!c) return false;
            const t = c.ownerDocument.elementFromPoint(x, y);
            const a = citeAnchorOf(t);
            if (a) {
                const dest = destOf(a);
                if (!dest || classifyDestName(dest) === "other") return false;
                if (dest.startsWith("cite.")) {
                    deps.openCard(a);
                    return true;
                }
                return deps.openUsagesFor(dest, a);
            }
            const dest = inspectDestName(x, y, t);
            if (!dest) return false;
            const span =
                (t as Element | null)?.closest?.(".textLayer span") ?? null;
            return deps.openUsagesFor(dest, span, {
                left: x - 1,
                right: x + 1,
                top: y - 1,
                bottom: y + 1,
            });
        },
        inspectDestAt(x, y) {
            const c = deps.container();
            if (!c) return null;
            const t = c.ownerDocument.elementFromPoint(x, y);
            const a = citeAnchorOf(t);
            if (a) {
                const dest = destOf(a);
                return dest && classifyDestName(dest) !== "other"
                    ? { dest }
                    : null;
            }
            const dest = inspectDestName(x, y, t);
            return dest ? { dest } : null;
        },
        destHotAt(x, y) {
            const c = deps.container();
            if (!c) return null;
            const t = c.ownerDocument.elementFromPoint(x, y);
            const dest = inspectDestName(x, y, t);
            if (!dest) return null;
            const pt = deps.destIndex.destPoint.get(dest);
            const els = pt
                ? bandElsNear(
                      deps.pageDiv,
                      pt.page,
                      pt.frac,
                      pt.fx ?? undefined,
                  )
                : [];
            return { dest, els };
        },
    };
};

// ================================================================ 导航队列

export const createPdfNav = (deps: {
    session(): PdfSession | null;
    pdfDoc(): PdfDocLike | null;
    getHandle(): PaneHandle;
    destNames: ReadonlySet<string>;
    closeAll(): void;
    onNavBegin(): void;
    onDestJump(
        dest: unknown,
        pre: Pos,
        post: Pos,
        source?: NavJumpSource,
    ): void;
    flashDest(dest: unknown): void;
}) => {
    let origGoTo: ((dest: unknown) => Promise<void>) | null = null;
    let wrappedLs: LinkServiceLike | null = null;
    let navChain: Promise<void> = Promise.resolve();
    let navSeq = 0;
    let mirrorSeq = 0;
    const enqueueNav = (task: () => Promise<void>) => {
        navChain = navChain.then(task, task);
        return navChain;
    };

    const goToDest = (
        dest: unknown,
        source: NavJumpSource = "link",
    ): Promise<void> => {
        const orig = origGoTo;
        if (!orig) return Promise.resolve();
        const my = ++navSeq;
        return enqueueNav(async () => {
            if (my !== navSeq) return;
            deps.onNavBegin();
            deps.closeAll();
            if (typeof dest === "string") {
                try {
                    if (!(await deps.pdfDoc()?.getDestination(dest))) return;
                } catch {
                    return;
                }
                if (my !== navSeq) return;
            }
            const pre = capturePos(deps.getHandle());
            try {
                await orig(dest);
            } catch {
                return;
            }
            if (my !== navSeq) return;
            deps.onDestJump(dest, pre, capturePos(deps.getHandle()), source);
            deps.flashDest(dest);
        });
    };

    const mirrorDest = async (
        dest: unknown,
    ): Promise<{ pre: Pos; post: Pos } | null> => {
        const s = deps.session();
        const orig = origGoTo;
        if (!s || !orig) return null;
        // 绝不把源 PDF 的间接引用或源坐标系显式数组直接喂给对侧 PDF（须由上层走 mapper 映射）
        if (Array.isArray(dest)) return null;
        if (
            dest != null &&
            typeof dest === "object" &&
            (dest as { u?: unknown }).u === 1
        ) {
            const raw = String((dest as { id?: unknown }).id ?? "");
            const cand =
                pdfCiteDests(deps.destNames, raw)[0] ??
                (raw.startsWith("bib.")
                    ? pdfCiteDests(deps.destNames, raw.slice(4))[0]
                    : undefined);
            if (!cand) return null;
            dest = cand;
        }
        const my = ++mirrorSeq;
        if (typeof dest === "string") {
            try {
                const d = await deps.pdfDoc()?.getDestination(dest);
                if (!d) return null;
            } catch {
                return null;
            }
            if (my !== mirrorSeq) return null;
        }
        let r: { pre: Pos; post: Pos } | null = null;
        await enqueueNav(async () => {
            if (my !== mirrorSeq) return;
            const pre = capturePos(deps.getHandle());
            try {
                await orig(dest);
            } catch {
                return;
            }
            if (my !== mirrorSeq) return;
            r = { pre, post: capturePos(deps.getHandle()) };
        });
        return r;
    };

    createEffect(() => {
        const s = deps.session();
        if (!s || !s.loaded()) return;
        const ls = s.linkService as unknown as LinkServiceLike;
        if (wrappedLs === ls) return;
        wrappedLs = ls;
        ls._ignoreDestinationZoom = true;
        origGoTo = ls.goToDestination.bind(ls);
        ls.goToDestination = (dest: unknown) => goToDest(dest, "link");
    });

    return { mirrorDest, goToDest };
};
