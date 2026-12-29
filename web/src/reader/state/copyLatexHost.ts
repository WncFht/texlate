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
import {
    copyLatexMode,
    copyText,
    mathIsInline,
    mathTexFrom,
    mathTexSync,
    pdfGeomapLatexForSelection,
    pdfSeqsForText,
    resolveGeomapMath,
    selChunks,
    selectionEndPoints,
    type MathTex,
} from "../cite/copyLatex";
import type { CmdCtx, Command, Registry } from "../cmd/commands";
import { MATH_SEL } from "../cmd/hitContext";
import type { ReaderStore } from "./readerStore";

export interface LatexCardState {
    rect: DOMRect;
    tex: MathTex | null;
    load?: () => Promise<MathTex | null>;
    inline: boolean;
}

const PDF_DRAG_GUARD_PX = 5;

export function createCopyLatexHost(deps: {
    store: ReaderStore;
    reg: Registry<CmdCtx>;
    setLatexCard(v: LatexCardState | null): void;
    chunkOf?(key: string): DualChunk | undefined;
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
        const out: { kind: string; bodyEl?: HTMLElement; side: string }[] = [];
        for (const side of ["original", "translated"] as const) {
            const h = store.handles()[side];
            if (!h) continue;
            out.push({
                kind: store.view(),
                bodyEl: "bodyEl" in h ? h.bodyEl() : undefined,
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

    const openMathCard = (el: Element) => {
        const rect = el.getClientRects()[0] ?? el.getBoundingClientRect();
        const sync = mathTexSync(el, { phOf: phOfEl });
        setLatexCard({
            rect,
            tex: sync,
            inline: mathIsInline(el),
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
                pdfHandle && "sentOverlay" in pdfHandle
                    ? pdfHandle.sentOverlay
                    : undefined;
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

    const latexCmds: Command<CmdCtx>[] = [
        {
            id: "math.copyTex",
            title: "menu.math.copyTex",
            sec: "math",
            when: "math.tex || math.mathml",
            run: (c) => {
                const el = c.hit.math.el;
                if (el) {
                    return copyMath(el).catch((e) => {
                        toast.err(errText(e));
                    });
                }
                const tex = c.hit.math.tex?.trim();
                if (!tex) return;
                return copyMathTex({ tex, approx: false }).catch((e) => {
                    toast.err(errText(e));
                });
            },
        },
        {
            id: "chunk.copyTex",
            title: "menu.chunk.copyTex",
            sec: "chunk",
            when: "chunk.intSeq && view != 'dom'",
            run: async (c) => {
                const id = store.taskId();
                const seq = c.hit.chunk.intSeq;
                if (!id || seq == null) {
                    toast.err(t.reader.copyLatex.failed);
                    return;
                }
                try {
                    const res = await api.taskLatex(id, {
                        seqs: [seq],
                        mode: "whole",
                    });
                    await finishLatexRes(res, [seq]);
                } catch (e) {
                    toast.err(errText(e));
                }
            },
        },
        {
            id: "sel.copyTex",
            title: "menu.sel.copyTex",
            sec: "sel",
            bar: true,
            when: "sel.text && view != 'dom' && (sel.inChunk || view == 'pdf')",
            run: (c) => runSelLatex(c),
        },
    ];
    for (const cmd of latexCmds) reg.register(cmd);

    const pdfMathHitAt = (e: MouseEvent) => {
        const target = e.target as Element | null;
        const pane = target?.closest?.(".pane-pdf");
        if (!pane) return null;
        const rawSide = pane.getAttribute("data-side");
        const side: "en" | "zh" =
            rawSide === "translated" || rawSide === "zh" ? "zh" : "en";
        const docSide = side === "zh" ? "translated" : "original";
        const handle = store.handles()[docSide];
        const ov =
            handle && "sentOverlay" in handle ? handle.sentOverlay : undefined;
        const smIdx = store.sentmapIndex();
        if (!ov || !smIdx) return null;
        const pt = ov.pointFromClient(e.clientX, e.clientY, target);
        const gm = resolveGeomapMath(smIdx, chunkBySeq, side, pt);
        return gm ? { ov, side, gm } : null;
    };

    const attachMathClick = (): (() => void) => {
        let downPt: { x: number; y: number } | null = null;
        const onPointerDown = (e: PointerEvent) => {
            downPt = { x: e.clientX, y: e.clientY };
        };
        const onPointerCancel = () => {
            downPt = null;
        };
        const onPdfClickCapture = (e: MouseEvent) => {
            if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
            const rawTgt = e.target as Node | null;
            const tgtEl =
                rawTgt instanceof Element
                    ? rawTgt
                    : (rawTgt?.parentElement ?? null);
            if (
                tgtEl?.closest?.(
                    "a, button, input, textarea, select, [contenteditable]",
                )
            ) {
                return;
            }
            const dp = downPt;
            if (
                dp &&
                Math.hypot(e.clientX - dp.x, e.clientY - dp.y) >
                    PDF_DRAG_GUARD_PX
            ) {
                return;
            }
            const hit = pdfMathHitAt(e);
            if (!hit) return;
            if (e.altKey) {
                e.preventDefault();
                e.stopPropagation();
                void copyMathTex(hit.gm.tex).catch((err) =>
                    toast.err(errText(err)),
                );
                return;
            }
            // 仅独立展示式公式（d=1）响应无修饰键单击开卡；行内公式保留给句级对位跳转。
            if (hit.gm.inline) return;
            const sel = document.getSelection();
            if (sel && !sel.isCollapsed) return;
            e.stopPropagation();
            const rects = hit.side === "zh" ? hit.gm.math.z : hit.gm.math.e;
            const rect =
                hit.ov.clientRectsOf(rects)[0] ??
                new DOMRect(e.clientX, e.clientY, 1, 1);
            setLatexCard({
                rect,
                tex: hit.gm.tex,
                inline: false,
            });
        };
        const onDocClick = (e: MouseEvent) => {
            const target = e.target as Element | null;
            if (!target?.closest) return;
            const el = target.closest(MATH_SEL);
            if (!el) return;
            const host = clPanes().find((p) => p.bodyEl?.contains(el));
            if (!host) return;
            if (e.altKey) {
                void copyMath(el).catch((err) => toast.err(errText(err)));
                return;
            }
            openMathCard(el);
        };
        document.addEventListener("pointerdown", onPointerDown, true);
        document.addEventListener("pointercancel", onPointerCancel, true);
        document.addEventListener("click", onPdfClickCapture, true);
        document.addEventListener("click", onDocClick);
        return () => {
            document.removeEventListener("pointerdown", onPointerDown, true);
            document.removeEventListener(
                "pointercancel",
                onPointerCancel,
                true,
            );
            document.removeEventListener("click", onPdfClickCapture, true);
            document.removeEventListener("click", onDocClick);
        };
    };

    return { copiedCharsMsg, attachMathClick };
}
