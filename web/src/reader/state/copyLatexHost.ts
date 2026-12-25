// state/copyLatexHost —— copy-latex 命令集与公式点击委托宿主（从 commandBus 拆出）。
// 接入 api.taskLatex(taskId, body)，公式卡走声明式 latexCard 信号。

import {
    api,
    errText,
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
    pdfSeqsForText,
    selChunks,
    type MathTex,
} from "../cite/copylatex";
import type { CmdCtx, Command, Registry } from "../cmd/commands";
import { MATH_SEL } from "../cmd/inspect";
import type { ReaderStore } from "./readerStore";

export interface LatexCardState {
    rect: DOMRect;
    tex: MathTex | null;
    load?: () => Promise<MathTex | null>;
    inline: boolean;
}

export function createCopyLatexHost(deps: {
    store: ReaderStore;
    reg: Registry<CmdCtx>;
    setLatexCard(v: LatexCardState | null): void;
}) {
    const { store, reg, setLatexCard } = deps;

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
        const live = store.liveBodyEl();
        if (live) out.push({ kind: "live", bodyEl: live, side: "zh" });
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

    const copyMath = async (el: Element): Promise<void> => {
        const r = await mathTexFrom(el);
        if (!r) {
            toast.err(t.reader.copyLatex.noSrc);
            return;
        }
        const ok = await copyText(r.tex);
        if (!ok) {
            toast.err(t.reader.copyLatex.failed);
            return;
        }
        toast.ok(copiedCharsMsg(r.tex.length, r.approx));
    };

    const openMathCard = (el: Element) => {
        const rect = el.getClientRects()[0] ?? el.getBoundingClientRect();
        const sync = mathTexSync(el);
        setLatexCard({
            rect,
            tex: sync,
            inline: mathIsInline(el),
            load: sync ? undefined : () => mathTexFrom(el),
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
        const id = store.taskId();
        if (!id) {
            toast.err(t.reader.copyLatex.failed);
            return;
        }
        const hit = c.hit;
        const req: LatexCutRequest = { seqs: [] };

        if (hit.view === "pdf") {
            const p0 = paneOfNode(hit.sel.range?.startContainer ?? null);
            const side: "en" | "zh" =
                hit.paneSide === "zh" ||
                p0?.side === "zh" ||
                p0?.side === "translated"
                    ? "zh"
                    : "en";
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
                if (!el) return;
                return copyMath(el).catch((e) => {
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

    const attachMathClick = (): (() => void) => {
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
        document.addEventListener("click", onDocClick);
        return () => document.removeEventListener("click", onDocClick);
    };

    return { copiedCharsMsg, attachMathClick };
}
