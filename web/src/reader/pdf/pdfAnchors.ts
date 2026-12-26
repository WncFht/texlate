/**
 * PDF 窗格对外句柄契约、DOM 几何计算、段落高亮/闪烁反馈、快捷键检视与串行导航队列。
 */

import { createEffect, onCleanup } from "solid-js";
import { colOf, COL_X_SPLIT, type DocId, type Pos } from "../logic/alignment";
import { capturePos, type PaneLike } from "../logic/sync";
import { classifyDestName } from "../logic/paneUtils";
import {
    destPointOf,
    type BibEntry,
    type CiteIndex,
    type PdfDocLike,
    type RefMeta,
} from "../cite/citations";
import { pdfCiteDests } from "../cite/usages";
import { MARKED_SEL, seqOfMarkedSpan } from "./pdfSeq";
import type { PdfDestIndex } from "./pdfDestIndex";
import type { PdfPageViewLike, PdfSession } from "./pdfSession";
import type { KeptRef, TaskSnapshot } from "../../api/client";

// ================================================================ 契约类型

export type PdfPageDivOf = (page: number) => HTMLElement | undefined;

export interface LinkServiceLike {
    goToDestination(dest: unknown): Promise<void>;
    _ignoreDestinationZoom?: boolean;
}

export interface PaneHandle extends PaneLike {
    readonly session: PdfSession | null;
    numPages(): number;
    pageNumber(): number;
    gotoPage(n: number): void;
    setScaleValue(v: string): void;
    setScale(v: number): void;
    capture(): Pos;
    jump(pos: Pos, viewportFrac?: number): void;
    scrollTopFor(pos: Pos): number | null;
    openFind(query?: string): void;
    mirrorDest?(dest: unknown): Promise<{ pre: Pos; post: Pos } | null>;
    posDest?(pos: Pos, viewportFrac?: number): Promise<unknown[] | null>;
    waitForPageTextLayer?(page: number, timeoutMs?: number): Promise<boolean>;
    dests?(): ReadonlySet<string>;
    escOpen?(layer: string): boolean;
    escClose?(layer: string): void;
    pdfjsState?(): { armed: boolean; selected: boolean };
    seqEls?(seq: number): HTMLElement[];
    seqPage?(seq: number): number | null;
    posAtPoint?(x: number, y: number): Pos | null;
    seqAtPoint?(x: number, y: number): number | null;
    flashAtPos?(pos: Pos): HTMLElement[];
    flashSeq?(seq: number, pos: Pos | null): HTMLElement[];
    seqLeaves?(seq: number): HTMLElement[];
    flashEls?(els: HTMLElement[]): void;
    hoverSeq?(seq: number | null, pos: Pos | null, cls: string): void;
    tintEls?(els: HTMLElement[], cls: string): void;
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
    annotName?: string;
    active?: boolean;
    /** 初始/当前缩放值（例如 "page-width"、"page-fit"、"150%"），供 pagesinit 读取 */
    scaleValue?: string;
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
    onDestJump?(dest: unknown, pre: Pos, post: Pos): void;
    onDocTitle?(title: string): void;
    onReload?(): void;
}

// ================================================================ DOM 纯工具

export const leafEls = (el: HTMLElement): HTMLElement[] => {
    if (el.tagName === "BR") return [];
    const kids = el.children;
    if (!kids.length) return [el];
    const out: HTMLElement[] = [];
    for (const k of kids) out.push(...leafEls(k as HTMLElement));
    return out;
};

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
        if (e.ctrlKey || e.metaKey) return;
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

// ================================================================ 闪/染双轨

export interface SeqFx {
    flashSeq(seq: number, pos: Pos | null): HTMLElement[];
    seqLeaves(seq: number): HTMLElement[];
    flashEls(els: HTMLElement[]): void;
    flashAtPos(pos: Pos): HTMLElement[];
    hoverSeq(seq: number | null, pos: Pos | null, cls: string): void;
    tintEls(els: HTMLElement[], cls: string): void;
    flashDest(dest: unknown): void;
    reapplyTint(): void;
}

export const createSeqFx = (deps: {
    container(): HTMLElement | undefined;
    pageViews(): PdfPageViewLike[];
    seqEls(seq: number): HTMLElement[];
    pageDiv: PdfPageDivOf;
    destIndex: PdfDestIndex;
    pdfDoc(): PdfDocLike | null;
}): SeqFx => {
    let saFlashEls: HTMLElement[] = [];
    let saFlashTimer = 0;
    let saFlashAt = 0;
    // 追踪全部异步延迟定时器（landingFlash 首拍与重试），卸载时 100% 清理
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
        if (els.length) saFlashAt = performance.now();
        for (const el of els) el.classList.add("sa-flash");
        saFlashTimer = window.setTimeout(() => {
            for (const el of els) el.classList.remove("sa-flash");
            saFlashEls = [];
        }, 1400);
    };

    let saTintEls: HTMLElement[] = [];
    let saTintCls = "";
    let saTintReq: { seq: number; pos: Pos | null; cls: string } | null = null;

    const saTint = (els: HTMLElement[], cls: string) => {
        const old = saTintCls;
        for (const el of saTintEls) {
            if (old) el.classList.remove(old);
        }
        saTintEls = els;
        saTintCls = els.length ? cls : "";
        for (const el of els) el.classList.add(cls);
    };

    const reTint = (req: { seq: number; pos: Pos | null; cls: string }) => {
        const leaves = deps.seqEls(req.seq).flatMap(leafEls);
        if (leaves.length) saTint(leaves, req.cls);
        else if (req.pos) saTint(bandElsAt(deps.pageDiv, req.pos), req.cls);
        else saTint([], req.cls);
    };

    const landingFlash = (pos: Pos | null, attempt = 0): void => {
        if (!pos || disposed) return;
        if (performance.now() - saFlashAt < 400) return;
        const div = deps.pageViews()[pos.page - 1]?.div;
        if (!div) return;
        const r = div.getBoundingClientRect();
        if (r.height <= 0 || r.width <= 0) return;
        const c = deps.container();
        const cy = r.top + r.height * pos.fraction + 4;
        let seq: number | null = null;
        if (c)
            for (const xf of [pos.x ?? 0.3, pos.x ?? 0.7, 0.3, 0.7, 0.5]) {
                const sp = c.ownerDocument
                    .elementFromPoint(r.left + r.width * xf, cy)
                    ?.closest<HTMLElement>(MARKED_SEL);
                if (sp && c.contains(sp)) {
                    seq = seqOfMarkedSpan(sp);
                    if (seq != null) break;
                }
            }
        let els: HTMLElement[] = [];
        if (seq != null) els = deps.seqEls(seq).flatMap(leafEls);
        if (!els.length) els = bandElsAt(deps.pageDiv, pos);
        if (els.length) {
            saFlash(els);
            return;
        }
        if (attempt < 2) schedule(() => landingFlash(pos, attempt + 1), 200);
    };

    const flashDest = async (dest: unknown): Promise<void> => {
        let pos: Pos | null = null;
        if (typeof dest === "string") {
            // Tier 2 单 dest 按需解析
            const pt = await deps.destIndex.resolveDest(dest);
            if (pt)
                pos = {
                    page: pt.page,
                    fraction: pt.frac,
                    x: pt.fx ?? undefined,
                };
        } else if (Array.isArray(dest)) {
            const pt = destPointOf(dest);
            const d = deps.pdfDoc();
            if (pt && d) {
                try {
                    const pnum = (await d.getPageIndex(pt.ref)) + 1;
                    const pg = await d.getPage(pnum);
                    const view = (pg as unknown as { view?: number[] }).view;
                    const h =
                        view && view.length >= 4
                            ? view[3]! - view[1]!
                            : pg.getViewport({ scale: 1 }).height;
                    const w =
                        view && view.length >= 4
                            ? view[2]! - view[0]!
                            : pg.getViewport({ scale: 1 }).width;
                    if (h > 0)
                        pos = {
                            page: pnum,
                            fraction:
                                pt.y == null
                                    ? 0.5
                                    : Math.min(
                                          Math.max(
                                              1 - (pt.y - (view?.[1] ?? 0)) / h,
                                              0,
                                          ),
                                          1,
                                      ),
                            x:
                                pt.x == null || !(w > 0)
                                    ? undefined
                                    : Math.min(
                                          Math.max(
                                              (pt.x - (view?.[0] ?? 0)) / w,
                                              0,
                                          ),
                                          1,
                                      ),
                        };
                } catch {
                    /* ignore */
                }
            }
        }
        if (pos && !disposed) schedule(() => landingFlash(pos), 180);
    };

    const flashAtPos = (pos: Pos): HTMLElement[] => {
        const els = bandElsAt(deps.pageDiv, pos);
        if (els.length) saFlash(els);
        return els;
    };

    onCleanup(() => {
        disposed = true;
        window.clearTimeout(saFlashTimer);
        for (const id of pendingTimers) window.clearTimeout(id);
        pendingTimers.clear();
        for (const el of saFlashEls) el.classList.remove("sa-flash");
        saFlashEls = [];
        for (const el of saTintEls)
            if (saTintCls) el.classList.remove(saTintCls);
        saTintEls = [];
    });

    return {
        flashSeq(seq, pos) {
            const leaves = deps.seqEls(seq).flatMap(leafEls);
            if (leaves.length) {
                saFlash(leaves);
                return leaves;
            }
            return pos ? flashAtPos(pos) : [];
        },
        seqLeaves: (seq) => deps.seqEls(seq).flatMap(leafEls),
        flashEls(els) {
            if (els.length) saFlash(els);
        },
        flashAtPos,
        hoverSeq(seq, pos, cls) {
            if (seq == null) {
                if (saTintCls === "" || saTintCls === cls) {
                    saTintReq = null;
                    saTint([], cls);
                }
                return;
            }
            saTintReq = { seq, pos, cls };
            const leaves = deps.seqEls(seq).flatMap(leafEls);
            if (leaves.length) saTint(leaves, cls);
            else if (pos) saTint(bandElsAt(deps.pageDiv, pos), cls);
            else saTint([], cls);
        },
        tintEls: (els, cls) => saTint(els, cls),
        flashDest: (dest) => void flashDest(dest),
        reapplyTint() {
            if (saTintReq) reTint(saTintReq);
        },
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
        // 按需触发全词表解析（首次右键/Inspect 探测时懒启动）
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
    onDestJump(dest: unknown, pre: Pos, post: Pos): void;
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

    const mirrorDest = async (
        dest: unknown,
    ): Promise<{ pre: Pos; post: Pos } | null> => {
        const s = deps.session();
        const orig = origGoTo;
        if (!s || !orig) return null;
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
        if (typeof dest === "string") {
            try {
                const d = await deps.pdfDoc()?.getDestination(dest);
                if (!d) return null;
            } catch {
                return null;
            }
        }
        const my = ++mirrorSeq;
        let r: { pre: Pos; post: Pos } | null = null;
        await enqueueNav(async () => {
            if (my !== mirrorSeq) return;
            const pre = capturePos(deps.getHandle());
            try {
                await orig(dest);
            } catch {
                return;
            }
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
        const orig = ls.goToDestination.bind(ls);
        origGoTo = orig;
        ls.goToDestination = (dest: unknown) => {
            const my = ++navSeq;
            return enqueueNav(async () => {
                if (my !== navSeq) return;
                deps.onNavBegin();
                deps.closeAll();
                if (typeof dest === "string") {
                    try {
                        if (!(await deps.pdfDoc()?.getDestination(dest)))
                            return;
                    } catch {
                        return;
                    }
                }
                const pre = capturePos(deps.getHandle());
                try {
                    await orig(dest);
                } catch {
                    return;
                }
                deps.onDestJump(dest, pre, capturePos(deps.getHandle()));
                deps.flashDest(dest);
            });
        };
    });

    return { mirrorDest };
};
