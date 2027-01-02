// state/copyLatexHost —— copy-latex 命令集与公式点击委托宿主（从 commandBus 拆出）。
// 接入 api.taskLatex(taskId, body)，公式卡走声明式 latexCard 信号。

import {
    api,
    errText,
    type DualChunk,
    type LatexCutRequest,
    type LatexCutResponse,
} from "../../api/client";
import { toast } from "../../stores/toastStore";
import { fmt, t } from "../../i18n";
import { paneSide } from "../logic/paneUtils";
import type { DocId } from "../logic/alignment";
import {
    copyLatexMode,
    copyText,
    DISPLAY_MATH_SEL,
    mathIsInline,
    mathTexFrom,
    mathTexSync,
    pdfGeomapLatexForSelection,
    pdfSeqsForText,
    selChunks,
    selectionEndPoints,
    type MathTex,
} from "../cite/copyLatex";
import type {
    GeomapMath,
    PdfSentOverlay,
    SentRect,
} from "../pdf/pdfSentOverlay";
import type { CmdCtx, Registry } from "../cmd/commands";
import { MATH_SEL } from "../cmd/hitContext";
import { OVERLAY_SURFACE_SEL } from "../cmd/keymap";
import type { ReaderStore } from "./readerStore";

export interface LatexCardState {
    rect: DOMRect;
    tex: MathTex | null;
    load?: () => Promise<MathTex | null>;
    inline: boolean;
    side?: DocId;
}

const docSideOf = (v: string | null | undefined): DocId | undefined =>
    v === "original" || v === "translated" ? v : undefined;

const PDF_DRAG_GUARD_PX = 5;
const CHIP_HIDE_DELAY_MS = 120;
const CHIP_FLASH_MS = 1200;
const CHIP_MARGIN_PX = 6;
const INTERACTIVE_SEL = `a, button, input, textarea, select, [contenteditable], .math-tex-btn, ${OVERLAY_SURFACE_SEL}`;
const PDF_HOVER_SKIP_SEL = ".fig-zoom-btn";

interface PdfMathHit {
    ov: PdfSentOverlay;
    side: "en" | "zh";
    math: GeomapMath;
    rect: SentRect;
    tex: MathTex | null;
    inline: boolean;
}

type HoveredDisplayMath =
    | {
          kind: "pdf";
          key: string;
          ov: PdfSentOverlay;
          side: "en" | "zh";
          math: GeomapMath;
          rect: SentRect;
          tex: MathTex | null;
          paneEl: Element | null;
      }
    | { kind: "dom"; el: Element; paneEl: Element | null };

const isSameHover = (
    a: HoveredDisplayMath | null,
    b: HoveredDisplayMath,
): boolean => {
    if (!a || a.kind !== b.kind) return false;
    return a.kind === "pdf"
        ? a.key === (b as typeof a).key
        : a.el === (b as typeof a).el;
};

const outermostDisplayMath = (el: Element, root: Element): Element => {
    let cur = el;
    let parent = cur.parentElement?.closest(DISPLAY_MATH_SEL) ?? null;
    while (parent && root.contains(parent)) {
        cur = parent;
        parent = cur.parentElement?.closest(DISPLAY_MATH_SEL) ?? null;
    }
    return cur;
};

export function createCopyLatexHost(deps: {
    store: ReaderStore;
    reg: Registry<CmdCtx>;
    setLatexCard(v: LatexCardState | null): void;
    chunkOf?(key: string): DualChunk | undefined;
    hasOpenCard?(): boolean;
    isClickSuppressed?(): boolean;
}) {
    const { store, reg, setLatexCard } = deps;

    const chunkByKey = (key: string): DualChunk | undefined =>
        deps.chunkOf
            ? deps.chunkOf(key)
            : store
                  .dual()
                  ?.chunks?.find(
                      (c) => String(c.seq) === key || c.chunk_id === key,
                  );

    const chunkBySeq = (seq: number): DualChunk | undefined =>
        chunkByKey(String(seq));

    const phOfEl = (el: Element, key: string): string | undefined => {
        const chunkKey = el.closest("[data-chunk]")?.getAttribute("data-chunk");
        if (!chunkKey) return undefined;
        return chunkByKey(chunkKey)?.ph?.[key];
    };

    const clPanes = () => {
        const out: {
            kind: string;
            bodyEl: HTMLElement | null;
            side: string;
        }[] = [];
        for (const side of ["original", "translated"] as const) {
            const h = store.handles()[side];
            if (!h) continue;
            out.push({
                kind: store.view(),
                bodyEl: h.kind !== "pdf" ? h.bodyEl : null,
                side: side === "translated" ? "zh" : "en",
            });
        }
        return out;
    };

    const copiedCharsMsg = (n: number, approx: boolean) =>
        fmt(t.reader.copyLatex.copiedChars, { n }) +
        (approx ? t.reader.copyLatex.approxTag : "");
    const copiedChunksMsg = (chunks: number, chars: number, approx: boolean) =>
        fmt(t.reader.copyLatex.copiedChunks, { n: chunks, m: chars }) +
        (approx ? t.reader.copyLatex.approxTag : "");

    const finishLatexRes = async (
        res: LatexCutResponse,
        reqSeqs: number[],
    ): Promise<void> => {
        const ok = await copyText(res.latex);
        if (!ok) {
            toast.err(t.reader.copyLatex.failed);
            return;
        }
        toast.ok(
            copiedChunksMsg(
                typeof res.chunks === "number" ? res.chunks : reqSeqs.length,
                res.latex.length,
                !!res.approx,
            ),
        );
    };

    const copyMathTex = async (r: MathTex): Promise<void> => {
        const ok = await copyText(r.tex);
        if (!ok) {
            toast.err(t.reader.copyLatex.failed);
            return;
        }
        toast.ok(copiedCharsMsg(r.tex.length, r.approx));
    };

    const copyMath = async (el: Element): Promise<void> => {
        const r = await mathTexFrom(el, { phOf: phOfEl });
        if (!r) {
            toast.err(t.reader.copyLatex.noSrc);
            return;
        }
        await copyMathTex(r);
    };

    const openMathCard = (el: Element, side?: DocId) => {
        const rect = el.getClientRects()[0] ?? el.getBoundingClientRect();
        const sync = mathTexSync(el, { phOf: phOfEl });
        const resolvedSide =
            side ??
            docSideOf(clPanes().find((p) => p.bodyEl?.contains(el))?.side);
        setLatexCard({
            rect,
            tex: sync,
            inline: mathIsInline(el),
            side: resolvedSide,
            load: sync ? undefined : () => mathTexFrom(el, { phOf: phOfEl }),
        });
    };

    const paneOfNode = (n: Node | null) => {
        const el = n
            ? n.nodeType === 3
                ? n.parentElement
                : (n as Element)
            : null;
        if (!el) return undefined;
        return clPanes().find((p) => p.bodyEl && p.bodyEl.contains(el));
    };

    const runSelLatex = async (c: CmdCtx): Promise<void> => {
        const hit = c.hit;
        const req: LatexCutRequest = { seqs: [] };

        if (hit.view === "pdf") {
            const range = hit.sel.range;
            const startEl = range
                ? range.startContainer.nodeType === 1
                    ? (range.startContainer as Element)
                    : range.startContainer.parentElement
                : null;
            const domSide =
                startEl?.closest(".pane")?.getAttribute("data-side") ?? null;
            const p0 = paneOfNode(range?.startContainer ?? null);
            const side: "en" | "zh" =
                hit.paneSide === "zh" ||
                domSide === "translated" ||
                domSide === "zh" ||
                p0?.side === "zh" ||
                p0?.side === "translated"
                    ? "zh"
                    : "en";
            const docSide = side === "zh" ? "translated" : "original";
            const pdfHandle = store.handles()[docSide];
            const ov =
                pdfHandle?.kind === "pdf" ? pdfHandle.sentOverlay : undefined;
            const smIdx = store.sentmapIndex();
            if (range && ov && smIdx) {
                const { startPt, endPt } = selectionEndPoints(
                    range,
                    ov.pointFromClient,
                );
                const resolved = pdfGeomapLatexForSelection(
                    smIdx,
                    chunkBySeq,
                    side,
                    startPt,
                    endPt,
                    copyLatexMode(),
                );
                if (resolved) {
                    await finishLatexRes(
                        {
                            latex: resolved.tex,
                            chunks: resolved.chunks,
                            approx: resolved.approx,
                            mode_used: resolved.mode,
                            files: [],
                        },
                        resolved.seqs,
                    );
                    return;
                }
            }
            const marked = (hit.sel.chunks ?? [])
                .map((k) => Number(k))
                .filter((n) => Number.isInteger(n));
            req.seqs = marked.length
                ? [...new Set(marked)].sort((a, b) => a - b)
                : pdfSeqsForText(store.dual(), hit.sel.text, side);
            req.mode = "whole";
        } else {
            const range = hit.sel.range;
            if (!range) {
                toast.err(t.reader.copyLatex.noSel);
                return;
            }
            const seqSet = new Set<number>();
            const headSide = paneOfNode(range.startContainer);
            const tailSide = paneOfNode(range.endContainer);
            let head: string | undefined;
            let tail: string | undefined;
            for (const p of clPanes()) {
                if (!p.bodyEl) continue;
                const r = selChunks(p.bodyEl, range);
                for (const s of r.seqs) seqSet.add(s);
                if (paneSide(p) !== "en") continue;
                if (p === headSide && r.head) head = r.head;
                if (p === tailSide && r.tail) tail = r.tail;
            }
            req.seqs = [...seqSet].sort((a, b) => a - b);
            const zhSide =
                hit.paneSide === "zh" ||
                (headSide != null && paneSide(headSide) === "zh");
            if (zhSide) {
                req.mode = "whole";
            } else {
                req.mode = copyLatexMode();
                if (req.mode === "sent") {
                    if (head) req.head = head;
                    if (tail) req.tail = tail;
                }
            }
        }
        const id = store.taskId();
        if (!id) {
            toast.err(t.reader.copyLatex.failed);
            return;
        }
        if (!req.seqs.length) {
            toast.err(t.reader.copyLatex.noChunks);
            return;
        }
        try {
            const res = await api.taskLatex(id, req);
            await finishLatexRes(res, req.seqs);
        } catch (e) {
            toast.err(errText(e));
        }
    };

    reg.register({
        id: "sel.copyTex",
        title: "menu.sel.copyTex",
        sec: "sel",
        bar: true,
        when: (c) =>
            !!c.hit.sel.trimmed &&
            c.hit.view !== "dom" &&
            (c.hit.sel.inChunk || c.hit.view === "pdf"),
        run: (c) => runSelLatex(c),
    });

    const pdfMathHitAt = (
        clientX: number,
        clientY: number,
        target: EventTarget | null,
        explicitSide?: DocId,
        displayOnly = false,
        timeStamp?: number,
    ): PdfMathHit | null => {
        const el = target instanceof Element ? target : null;
        const pane = el?.closest?.(".pane-pdf");
        let side: "en" | "zh";
        if (pane) {
            const rawSide = pane.getAttribute("data-side");
            side = rawSide === "translated" || rawSide === "zh" ? "zh" : "en";
        } else if (explicitSide) {
            side = explicitSide === "translated" ? "zh" : "en";
        } else {
            return null;
        }
        const docSide = side === "zh" ? "translated" : "original";
        const handle = store.handles()[docSide];
        const ov = handle?.kind === "pdf" ? handle.sentOverlay : undefined;
        const smIdx = store.sentmapIndex();
        if (!ov || !smIdx) return null;
        const pt = ov.pointFromClient(clientX, clientY, el, timeStamp);
        if (!pt) return null;
        const hit = smIdx.hitMathAt(
            side,
            pt.page,
            pt.nx,
            pt.ny,
            displayOnly ? { displayOnly: true } : undefined,
        );
        if (!hit) return null;
        const m = hit.math;
        const raw = m.t?.trim() || chunkBySeq(m.s)?.ph?.[m.tok]?.trim();
        return {
            ov,
            side,
            math: m,
            rect: hit.rect,
            tex: raw ? { tex: raw, approx: false } : null,
            inline: m.d === 0,
        };
    };

    const rectOfPdfMath = (
        hit: PdfMathHit,
        fallbackX: number,
        fallbackY: number,
    ): DOMRect =>
        hit.ov.clientRectsOf([hit.rect])[0] ??
        new DOMRect(fallbackX, fallbackY, 1, 1);

    // 单例悬停微标（静止 0 DOM 节点）与 PDF inspect 数学框槽状态
    let chipEl: HTMLButtonElement | null = null;
    let hovered: HoveredDisplayMath | null = null;
    let chipReqSeq = 0;
    let hideTimer = 0;
    let flashTimer = 0;
    let inspectMathOv: PdfSentOverlay | null = null;

    const clearChipTimers = () => {
        window.clearTimeout(hideTimer);
        hideTimer = 0;
    };

    const resetChipLabel = () => {
        window.clearTimeout(flashTimer);
        flashTimer = 0;
        if (chipEl) {
            chipEl.textContent = t.reader.copyLatex.chip;
            delete chipEl.dataset.copied;
        }
    };

    const flashChipCopied = () => {
        if (!chipEl) return;
        window.clearTimeout(flashTimer);
        chipEl.textContent = t.reader.copyLatex.copied;
        chipEl.dataset.copied = "true";
        flashTimer = window.setTimeout(resetChipLabel, CHIP_FLASH_MS);
    };

    const hideHover = () => {
        clearChipTimers();
        chipReqSeq++;
        if (hovered?.kind === "pdf") hovered.ov.clearSlot("math");
        hovered = null;
        resetChipLabel();
        chipEl?.remove();
    };

    const scheduleHideHover = () => {
        clearChipTimers();
        hideTimer = window.setTimeout(hideHover, CHIP_HIDE_DELAY_MS);
    };

    const placeChip = (rect: DOMRect, paneEl?: Element | null) => {
        if (!chipEl) return;
        const w = chipEl.offsetWidth || 68;
        const h = chipEl.offsetHeight || 22;
        const vw = window.innerWidth;
        const vh = window.innerHeight;
        const left = Math.min(
            Math.max(CHIP_MARGIN_PX, rect.right - w),
            Math.max(CHIP_MARGIN_PX, vw - w - CHIP_MARGIN_PX),
        );
        const paneTop = paneEl ? paneEl.getBoundingClientRect().top : 0;
        const minTop = Math.max(CHIP_MARGIN_PX, paneTop + 4);
        let top = rect.top - h - 2;
        if (top < minTop) top = rect.bottom + 2;
        top = Math.min(
            Math.max(CHIP_MARGIN_PX, top),
            Math.max(CHIP_MARGIN_PX, vh - h - CHIP_MARGIN_PX),
        );
        chipEl.style.left = `${left}px`;
        chipEl.style.top = `${top}px`;
    };

    const ensureChip = (): HTMLButtonElement => {
        if (chipEl) return chipEl;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "math-tex-btn";
        btn.textContent = t.reader.copyLatex.chip;
        btn.setAttribute("aria-label", t.reader.copyLatex.chip);
        btn.addEventListener("pointerenter", clearChipTimers);
        btn.addEventListener("pointerleave", scheduleHideHover);
        btn.addEventListener("pointerdown", (e) => {
            e.preventDefault();
            e.stopPropagation();
        });
        btn.addEventListener("click", (e) => {
            e.preventDefault();
            e.stopPropagation();
            const reqCur = hovered;
            if (!reqCur) return;
            const reqSide: DocId | undefined =
                reqCur.kind === "pdf"
                    ? reqCur.side === "zh"
                        ? "translated"
                        : "original"
                    : docSideOf(reqCur.paneEl?.getAttribute("data-side"));
            const reqSeq = ++chipReqSeq;
            const isStale = () => reqSeq !== chipReqSeq || hovered !== reqCur;
            const handleResult = (tex: MathTex | null, rect: DOMRect): void => {
                if (isStale()) return;
                if (!tex || tex.approx) {
                    setLatexCard({ rect, tex, inline: false, side: reqSide });
                    hideHover();
                    return;
                }
                void copyText(tex.tex).then((ok) => {
                    if (isStale()) return;
                    if (ok) {
                        toast.ok(copiedCharsMsg(tex.tex.length, false));
                        flashChipCopied();
                    } else {
                        toast.err(t.reader.copyLatex.failed);
                        setLatexCard({
                            rect,
                            tex,
                            inline: false,
                            side: reqSide,
                        });
                        hideHover();
                    }
                });
            };
            if (reqCur.kind === "pdf") {
                const rect =
                    reqCur.ov.clientRectsOf([reqCur.rect])[0] ??
                    new DOMRect(e.clientX, e.clientY, 1, 1);
                handleResult(reqCur.tex, rect);
                return;
            }
            const rect = reqCur.el.getBoundingClientRect();
            const sync = mathTexSync(reqCur.el, { phOf: phOfEl });
            if (sync) {
                handleResult(sync, rect);
                return;
            }
            void mathTexFrom(reqCur.el, { phOf: phOfEl })
                .then((res) => handleResult(res, rect))
                .catch(() => {
                    if (isStale()) return;
                    setLatexCard({
                        rect,
                        tex: null,
                        inline: false,
                        side: reqSide,
                    });
                    hideHover();
                });
        });
        chipEl = btn;
        return btn;
    };

    const showHover = (next: HoveredDisplayMath, rect: DOMRect) => {
        clearChipTimers();
        if (
            hovered?.kind === "pdf" &&
            hovered.ov !== (next.kind === "pdf" ? next.ov : null)
        ) {
            hovered.ov.clearSlot("math");
        }
        if (!isSameHover(hovered, next)) {
            chipReqSeq++;
            resetChipLabel();
            if (next.kind === "pdf") {
                const rects = next.side === "zh" ? next.math.z : next.math.e;
                next.ov.setSlot("math", rects);
            }
        }
        hovered = next;
        const btn = ensureChip();
        if (!btn.isConnected) document.body.appendChild(btn);
        placeChip(rect, next.paneEl);
    };

    const clearMathHover = () => {
        if (!inspectMathOv) return;
        inspectMathOv.clearSlot("math");
        inspectMathOv = null;
    };

    const hoverMathAt = (
        el: Element | null,
        side: DocId | null,
        clientX: number,
        clientY: number,
    ): boolean => {
        if (!side || store.view() !== "pdf") {
            clearMathHover();
            return false;
        }
        const hit = pdfMathHitAt(clientX, clientY, el, side);
        if (!hit) {
            clearMathHover();
            return false;
        }
        if (inspectMathOv && inspectMathOv !== hit.ov) {
            inspectMathOv.clearSlot("math");
        }
        inspectMathOv = hit.ov;
        hit.ov.setSlot("math", hit.side === "zh" ? hit.math.z : hit.math.e);
        return true;
    };

    const openMathAt = (
        el: Element | null,
        side: DocId,
        clientX: number,
        clientY: number,
    ): boolean => {
        if (store.view() === "pdf") {
            const hit = pdfMathHitAt(clientX, clientY, el, side);
            if (!hit) return false;
            setLatexCard({
                rect: rectOfPdfMath(hit, clientX, clientY),
                tex: hit.tex,
                inline: hit.inline,
                side,
            });
            return true;
        }
        const h = store.handles()[side];
        const body = h && h.kind !== "pdf" ? h.bodyEl : null;
        const mathEl =
            el?.closest?.(MATH_SEL) ?? el?.closest?.(DISPLAY_MATH_SEL);
        if (!body || !mathEl || !body.contains(mathEl)) return false;
        openMathCard(mathEl, side);
        return true;
    };

    const attachMathClick = (): (() => void) => {
        let downPt: { x: number; y: number } | null = null;
        let moveRaf = 0;
        let pendingMove: PointerEvent | null = null;
        const cancelPendingMove = () => {
            if (moveRaf) {
                cancelAnimationFrame(moveRaf);
                moveRaf = 0;
            }
            pendingMove = null;
        };
        const isDragged = (e: MouseEvent): boolean =>
            e.detail > 0 &&
            downPt != null &&
            Math.hypot(e.clientX - downPt.x, e.clientY - downPt.y) >
                PDF_DRAG_GUARD_PX;
        const onPointerDown = (e: PointerEvent) => {
            cancelPendingMove();
            downPt = { x: e.clientX, y: e.clientY };
            const target = e.target instanceof Element ? e.target : null;
            if (hovered && !target?.closest(".math-tex-btn")) hideHover();
        };
        const onPointerCancel = () => {
            cancelPendingMove();
            downPt = null;
        };
        const onDocPointerLeave = () => {
            cancelPendingMove();
            if (hovered) hideHover();
        };
        const handlePointerMove = (e: PointerEvent) => {
            // ⌘/Ctrl Inspect 激活时立刻让位，避免残留悬停微标与 math 槽
            if (e.metaKey || e.ctrlKey) {
                if (hovered) hideHover();
                return;
            }
            if (deps.hasOpenCard?.()) {
                if (hovered) hideHover();
                return;
            }
            const target = e.target as Element | null;
            if (target?.closest?.(".math-tex-btn")) {
                clearChipTimers();
                return;
            }
            const pdfPane = target?.closest?.(".pane-pdf");
            if (pdfPane) {
                if (target?.closest?.(PDF_HOVER_SKIP_SEL)) {
                    if (hovered) scheduleHideHover();
                    return;
                }
                const hit = pdfMathHitAt(
                    e.clientX,
                    e.clientY,
                    target,
                    undefined,
                    true,
                    e.timeStamp,
                );
                if (hit) {
                    const next: HoveredDisplayMath = {
                        kind: "pdf",
                        key: `pdf:${hit.side}:${hit.math.id}`,
                        ov: hit.ov,
                        side: hit.side,
                        math: hit.math,
                        rect: hit.rect,
                        tex: hit.tex,
                        paneEl: pdfPane,
                    };
                    if (isSameHover(hovered, next)) {
                        clearChipTimers();
                        return;
                    }
                    showHover(next, rectOfPdfMath(hit, e.clientX, e.clientY));
                    return;
                }
                if (hovered) scheduleHideHover();
                return;
            }
            const rawDisplay = target?.closest?.(DISPLAY_MATH_SEL) ?? null;
            if (rawDisplay) {
                const host = clPanes().find((p) =>
                    p.bodyEl?.contains(rawDisplay),
                );
                if (host?.bodyEl) {
                    const el = outermostDisplayMath(rawDisplay, host.bodyEl);
                    const next: HoveredDisplayMath = {
                        kind: "dom",
                        el,
                        paneEl: el.closest(".pane"),
                    };
                    if (isSameHover(hovered, next)) {
                        clearChipTimers();
                        return;
                    }
                    showHover(next, el.getBoundingClientRect());
                    return;
                }
            }
            if (hovered) scheduleHideHover();
        };
        const onPointerMove = (e: PointerEvent) => {
            if (e.pointerType === "touch" || e.buttons !== 0) return;
            pendingMove = e;
            if (!moveRaf) {
                moveRaf = requestAnimationFrame(() => {
                    moveRaf = 0;
                    const ev = pendingMove;
                    pendingMove = null;
                    if (ev) handlePointerMove(ev);
                });
            }
        };
        const onScrollOrResize = () => {
            cancelPendingMove();
            if (hovered) hideHover();
            clearMathHover();
        };
        const onPdfClickCapture = (e: MouseEvent) => {
            if (deps.isClickSuppressed?.()) {
                downPt = null;
                return;
            }
            if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
            const rawTgt = e.target as Node | null;
            const tgtEl =
                rawTgt instanceof Element
                    ? rawTgt
                    : (rawTgt?.parentElement ?? null);
            if (tgtEl?.closest?.(INTERACTIVE_SEL)) {
                return;
            }
            if (isDragged(e)) return;
            const hit = pdfMathHitAt(
                e.clientX,
                e.clientY,
                tgtEl,
                undefined,
                !e.altKey,
                e.timeStamp,
            );
            if (!hit) return;
            if (e.altKey) {
                downPt = null;
                e.preventDefault();
                e.stopPropagation();
                if (!hit.tex) {
                    toast.err(t.reader.copyLatex.noSrc);
                    return;
                }
                void copyMathTex(hit.tex).catch((err) =>
                    toast.err(errText(err)),
                );
                return;
            }
            const sel = document.getSelection();
            if (sel && !sel.isCollapsed) return;
            downPt = null;
            e.stopPropagation();
            setLatexCard({
                rect: rectOfPdfMath(hit, e.clientX, e.clientY),
                tex: hit.tex,
                inline: false,
                side: hit.side === "zh" ? "translated" : "original",
            });
        };
        const onDocClick = (e: MouseEvent) => {
            const dragged = isDragged(e);
            downPt = null;
            if (deps.isClickSuppressed?.()) return;
            if (
                dragged ||
                e.button !== 0 ||
                e.metaKey ||
                e.ctrlKey ||
                e.shiftKey
            ) {
                return;
            }
            const target = e.target as Element | null;
            if (!target?.closest || target.closest(INTERACTIVE_SEL)) return;
            const el =
                target.closest(MATH_SEL) ?? target.closest(DISPLAY_MATH_SEL);
            if (!el) return;
            const host = clPanes().find((p) => p.bodyEl?.contains(el));
            if (!host) return;
            if (e.altKey) {
                e.preventDefault();
                e.stopPropagation();
                void copyMath(el).catch((err) => toast.err(errText(err)));
                return;
            }
            // 与 PDF 对齐：普通左键仅对展示公式开卡，行内公式让位给句级跳转与划词。
            if (mathIsInline(el)) return;
            const sel = document.getSelection();
            if (sel && !sel.isCollapsed) return;
            e.stopPropagation();
            openMathCard(el, docSideOf(host.side));
        };
        document.addEventListener("pointerdown", onPointerDown, true);
        document.addEventListener("pointercancel", onPointerCancel, true);
        document.addEventListener("pointerleave", onDocPointerLeave);
        document.addEventListener("pointermove", onPointerMove);
        document.addEventListener("scroll", onScrollOrResize, {
            capture: true,
            passive: true,
        });
        window.addEventListener("resize", onScrollOrResize);
        window.addEventListener("blur", onScrollOrResize);
        document.addEventListener("click", onPdfClickCapture, true);
        document.addEventListener("click", onDocClick);
        return () => {
            cancelPendingMove();
            hideHover();
            clearMathHover();
            chipEl = null;
            document.removeEventListener("pointerdown", onPointerDown, true);
            document.removeEventListener(
                "pointercancel",
                onPointerCancel,
                true,
            );
            document.removeEventListener("pointerleave", onDocPointerLeave);
            document.removeEventListener("pointermove", onPointerMove);
            document.removeEventListener("scroll", onScrollOrResize, {
                capture: true,
            });
            window.removeEventListener("resize", onScrollOrResize);
            window.removeEventListener("blur", onScrollOrResize);
            document.removeEventListener("click", onPdfClickCapture, true);
            document.removeEventListener("click", onDocClick);
        };
    };

    return {
        copiedCharsMsg,
        attachMathClick,
        openMathAt,
        hoverMathAt,
        clearMathHover,
    };
}
