// state/commandBus —— 命令总线、单一 EscStack、右键菜单、FloatBar、copy-latex、
// cite-translate、⌘-Inspect 与句游标控制器（Strict DAG 第 3 层，仅依赖 readerStore + navController）。
//
// 重构要点：
//   - 全阅读器单一 EscStack：所有浮层（editor > cite > find > menu > info > help > sel）
//     统一由此栈塌层，彻底移除卡片/面板/DocInfo/ContextMenu 零散 Escape 监听；
//   - copy-latex 接入 api.taskLatex(taskId, body)（删除手写 defaultPost fetch），
//     公式卡走声明式 latexCard 信号（删除命令式 openLatexCard DOM render()）；
//   - cite-translate 直接消费 citeTranslate.ts 内置 pendingAuth 回放（删除 setAuthHost monkeypatch）；
//   - cursorHost 使用 cmd/cursor.ts 的 capture + suppressed 选项（零晚期绑定闭包技巧）；
//   - ⌘-Inspect 按下 accel 时按需调用 h.armInspect?.() 触发 pdfDestIndex 懒扫描。

import { createSignal, onCleanup, onMount } from "solid-js";
import {
    api,
    errText,
    type KeptRef,
    type LatexCutRequest,
    type LatexCutResponse,
} from "../../api/client";
import { settingsStore } from "../../stores/settings";
import { toast } from "../../stores/toastStore";
import { fmt, t } from "../../i18n";
import { other, type DocId } from "../logic/alignment";
import { chunkUntranslated } from "../logic/markdown";
import { paneSide } from "../logic/paneUtils";
import { capturePos } from "../logic/sync";
import type { BibEntry } from "../cite/citations";
import {
    createCiteTranslate,
    type CiteSubmitOutcome,
    type RefItem,
} from "../cite/citeTranslate";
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
import {
    makeCmdCtx,
    registerCommands,
    Registry,
    type CmdCtx,
    type CmdDeps,
    type Command,
} from "../cmd/commands";
import {
    collapseSelection,
    hasLiveSelection,
    snapshotHit,
    type HitCtx,
    type PaneSide,
} from "../cmd/hitctx";
import { attachReaderKeys, EscStack } from "../cmd/keymap";
import {
    makeCursor,
    segmentDoc,
    type Cursor,
    type SegSide,
    type SentMark,
} from "../cmd/cursor";
import { cmdLabel, menuItemsFor, useContextMenu } from "../chrome/ContextMenu";
import type { FloatBarApi, FloatBarItem } from "../chrome/FloatBar";
import type { PaneHandle } from "../pdf/pdfAnchors";
import type { DomPaneHandle } from "../panes/DomPane";
import type { ReaderStore } from "./readerStore";
import type { NavController } from "./navController";

export interface LatexCardState {
    rect: DOMRect;
    tex: MathTex | null;
    load?: () => Promise<MathTex | null>;
    inline: boolean;
}

const MATH_SEL = "math, .katex, mjx-container";
const ANCHOR_SEL =
    "a[href^='#'], .cite-ref, [data-bib-key], section.linkAnnotation a";
const CARD_CHROME_SEL =
    ".cite-card, .usage-card, .latex-card, button, input, textarea, select, [contenteditable='true']";
const EXT_LINK_SEL = "a[href^='http']";
const TITLE_SEL = ".ltx_title, h1, h2, h3, h4, h5, h6";

const ACCEL_IS_MAC = (() => {
    const nav = navigator as Navigator & {
        userAgentData?: { platform?: string };
    };
    const plat = nav.userAgentData?.platform ?? nav.platform ?? "";
    return /mac/i.test(plat);
})();

const isAccel = (e: MouseEvent | KeyboardEvent) =>
    ACCEL_IS_MAC ? e.metaKey : e.ctrlKey;

const normSide = (v: string | null | undefined): DocId | null =>
    v === "original" || v === "translated" ? v : null;

export interface InspectHandle {
    el: HTMLElement;
    bodyEl?(): HTMLElement | undefined;
    usageIndex?():
        | {
              forEl(
                  el: Element | null,
              ): { target: { el?: HTMLElement; kind: string } } | undefined;
          }
        | undefined;
    destAtPoint?(x: number, y: number, tol?: number): string | null;
    destHotAt?(
        x: number,
        y: number,
    ): { dest: string; els: HTMLElement[] } | null;
    inspectAt?(x: number, y: number): boolean;
    inspectDestAt?(x: number, y: number): { dest: unknown } | null;
    armInspect?(): void;
}

export interface InspectDeps {
    rootEl(): HTMLElement | undefined;
    handleOf(side: DocId): InspectHandle | undefined;
    pdfjsArmed?(side: DocId): boolean;
    anyPdfjsArmed?(): boolean;
    hasLiveSelection?(): boolean;
    mirror(dst: DocId, dest: unknown): void;
    enabled?(): boolean;
}

export function attachInspect(deps: InspectDeps): { dispose(): void } {
    let armed = false;
    let lastX = 0;
    let lastY = 0;
    let hotEls: Element[] = [];
    let curEl: HTMLElement | null = null;
    let moveTimer = 0;
    let pend: { x: number; y: number } | null = null;

    const clearFx = () => {
        for (const e of hotEls) e.classList.remove("insp-hot");
        hotEls = [];
        if (curEl) {
            curEl.style.cursor = "";
            curEl = null;
        }
    };

    const isTitleHit = (host: Element, el: Element | null) => {
        const titleEl = el?.closest?.(TITLE_SEL);
        return titleEl != null && host.contains(titleEl);
    };

    const hoverEval = (x: number, y: number) => {
        let hots: Element[] = [];
        let cur: HTMLElement | null = null;
        const el = document.elementFromPoint?.(x, y) ?? null;
        const side = normSide(
            el?.closest?.(".pane")?.getAttribute("data-side"),
        );
        const h = side ? deps.handleOf(side) : undefined;
        if (h && side && !deps.pdfjsArmed?.(side)) {
            const body = h.bodyEl?.();
            if (body) {
                if (el && body.contains(el)) {
                    const a = el.closest(ANCHOR_SEL);
                    if (a && body.contains(a)) {
                        hots = [a];
                    } else {
                        const entry = h.usageIndex?.()?.forEl(el);
                        const host = entry?.target.el;
                        if (
                            entry &&
                            host &&
                            (entry.target.kind !== "section" ||
                                isTitleHit(host, el))
                        ) {
                            hots = [host];
                        }
                    }
                }
            } else {
                const a = el?.closest?.("section.linkAnnotation a");
                if (a) {
                    hots = [a];
                } else if (el?.closest?.("[data-page-number]")) {
                    const hit = h.destHotAt?.(x, y);
                    if (hit) {
                        cur = h.el;
                        hots = hit.els;
                    }
                }
            }
        }
        if (hots.length !== hotEls.length || hots[0] !== hotEls[0]) {
            for (const e of hotEls) e.classList.remove("insp-hot");
            for (const e of hots) e.classList.add("insp-hot");
            hotEls = hots;
        }
        if (cur !== curEl) {
            if (curEl) curEl.style.cursor = "";
            if (cur) cur.style.cursor = "pointer";
            curEl = cur;
        }
    };

    const setArmed = (v: boolean) => {
        if (v === armed) return;
        armed = v;
        const root = deps.rootEl();
        const reveal = v && !(deps.anyPdfjsArmed?.() ?? false);
        root?.classList.toggle("insp-armed", reveal);
        if (v) {
            for (const s of ["original", "translated"] as const) {
                deps.handleOf(s)?.armInspect?.();
            }
            hoverEval(lastX, lastY);
        } else {
            clearFx();
        }
    };

    const onInspKey = (e: KeyboardEvent) => {
        const a = isAccel(e);
        if (a !== armed) setArmed(a);
    };
    const onInspMove = (e: PointerEvent) => {
        lastX = e.clientX;
        lastY = e.clientY;
        if (!armed) return;
        if (moveTimer) {
            pend = { x: e.clientX, y: e.clientY };
            return;
        }
        hoverEval(e.clientX, e.clientY);
        moveTimer = window.setTimeout(() => {
            moveTimer = 0;
            const p = pend;
            pend = null;
            if (p) hoverEval(p.x, p.y);
        }, 60);
    };
    const onInspBlur = () => setArmed(false);
    const onInspVis = () => {
        if (document.visibilityState !== "visible") setArmed(false);
    };
    const onInspClick = (e: MouseEvent) => {
        if (deps.enabled && !deps.enabled()) return;
        if (!isAccel(e) || e.detail === 0 || e.shiftKey) return;
        const target = e.target as Element | null;
        if (!target?.closest) return;
        if (target.closest(CARD_CHROME_SEL) || target.closest(EXT_LINK_SEL))
            return;
        if (deps.hasLiveSelection?.()) return;
        const side = normSide(target.closest(".pane")?.getAttribute("data-side"));
        if (!side) return;
        const h = deps.handleOf(side);
        if (!h || deps.pdfjsArmed?.(side)) return;
        const swallow = () => {
            e.preventDefault();
            e.stopPropagation();
        };
        const onMath = target.closest(MATH_SEL) != null;
        const inSurface = () => {
            const body = h.bodyEl?.();
            if (body) return body.contains(target);
            return (
                h.el.contains(target) &&
                target.closest("[data-page-number]") != null
            );
        };
        if (e.altKey) {
            const r = h.inspectDestAt?.(e.clientX, e.clientY) ?? null;
            if (r?.dest != null) {
                swallow();
                deps.mirror(other(side), r.dest);
                return;
            }
            if (onMath) return;
            if (inSurface()) swallow();
            return;
        }
        if (h.inspectAt?.(e.clientX, e.clientY)) {
            swallow();
            return;
        }
        if (onMath) return;
        if (inSurface()) swallow();
    };

    document.addEventListener("keydown", onInspKey, true);
    document.addEventListener("keyup", onInspKey, true);
    document.addEventListener("pointermove", onInspMove, true);
    document.addEventListener("click", onInspClick, true);
    window.addEventListener("blur", onInspBlur);
    document.addEventListener("visibilitychange", onInspVis);

    return {
        dispose() {
            document.removeEventListener("keydown", onInspKey, true);
            document.removeEventListener("keyup", onInspKey, true);
            document.removeEventListener("pointermove", onInspMove, true);
            document.removeEventListener("click", onInspClick, true);
            window.removeEventListener("blur", onInspBlur);
            document.removeEventListener("visibilitychange", onInspVis);
            if (moveTimer) {
                window.clearTimeout(moveTimer);
                moveTimer = 0;
            }
            setArmed(false);
            deps.rootEl()?.classList.remove("insp-armed");
            clearFx();
        },
    };
}

export function createCommandBus(
    store: ReaderStore,
    nav: NavController,
    refs: {
        panesEl(): HTMLDivElement | undefined;
        liveEl(): HTMLDivElement | undefined;
        shareBtnEl(): HTMLButtonElement | undefined;
    },
) {
    // ---------- 浮层状态（全部接入下方单一 EscStack） ----------
    const [helpOpen, setHelpOpen] = createSignal(false);
    const [shareOpen, setShareOpen] = createSignal(false);
    const [refsOpen, setRefsOpen] = createSignal(false);
    const [menuCard, setMenuCard] = createSignal<{
        rect: DOMRect;
        hit: HitCtx;
    } | null>(null);
    const [latexCard, setLatexCard] = createSignal<LatexCardState | null>(null);
    let refsDismiss: (() => void) | null = null;
    const setRefsDismiss = (fn: (() => void) | null) => {
        refsDismiss = fn;
    };

    // ---------- 命令注册表 ----------
    const reg = new Registry<CmdCtx>();
    registerCommands(reg, {});

    // ---------- 引用条目解析与跳链 ----------
    const citeLookup = (bibkey: string | null): BibEntry | undefined =>
        !bibkey
            ? undefined
            : (store.citeIndex().lookup(bibkey) ??
              store.citeIndex().lookup(bibkey.replace(/^bib\./, "")) ??
              store.citeIndex().lookup(`cite.${bibkey}`));

    const citeEntryOf = (
        cite: HitCtx["cite"],
    ): Pick<BibEntry, "label" | "text" | "arxivId" | "doi"> => {
        const e = citeLookup(cite.bibkey);
        return (
            e ?? {
                label: "",
                text: cite.entryText ?? "",
                arxivId: cite.arxivId ?? undefined,
                doi: cite.doi ?? undefined,
            }
        );
    };

    const citeKeyOf = (cite: HitCtx["cite"]): string =>
        citeLookup(cite.bibkey)?.key ?? cite.bibkey ?? cite.targetId ?? "";

    const citeKeepPayload = (cite: HitCtx["cite"]): KeptRef => {
        const e = citeEntryOf(cite);
        return {
            label: e.label || undefined,
            text: e.text || undefined,
            arxivId: e.arxivId,
            doi: e.doi,
            meta: store.citeMeta(citeKeyOf(cite)),
        };
    };

    const jumpToCite = (hit: HitCtx) => {
        const side = store.sideOfHit(hit);
        const h = store.handles()[side];
        const id = hit.cite.targetId;
        if (!h || !id) return;
        if ("jumpAnchor" in h && typeof h.jumpAnchor === "function") {
            h.jumpAnchor(id);
            return;
        }
        const ls = (h as PaneHandle).session?.linkService;
        if (ls) {
            void ls.goToDestination(id);
            return;
        }
        const tel = hit.cite.targetEl;
        if (tel instanceof HTMLElement) {
            nav.onNavBegin();
            const pre = capturePos(h);
            tel.scrollIntoView({ block: "start" });
            nav.onDestJump(side, id, pre, capturePos(h));
        }
    };

    const openMenuCard = (hit: HitCtx) => {
        const a = hit.cite.anchorEl;
        if (!a) return;
        const rect = a.getClientRects()[0] ?? a.getBoundingClientRect();
        setMenuCard({ rect, hit });
    };

    // ---------- find-usages 命令 ----------
    reg.register({
        id: "cite.usages",
        title: "menu.cite.usages",
        sec: "cite",
        when: "cite.targetExists && cite.targetKind != 'other'",
        run: (c) => {
            const h = store.handles()[store.sideOfHit(c.hit)];
            if (h && "openUsagesFor" in h) {
                h.openUsagesFor?.(
                    c.hit.cite.targetEl ?? c.hit.cite.targetId,
                    c.hit.cite.anchorEl,
                );
            }
        },
    });

    // ---------- cite-translate 编排（内置 pendingAuth，零 monkeypatch） ----------
    const ct = createCiteTranslate({
        body: () => {
            const s = store.task();
            if (!s) return undefined;
            return {
                model: s.model,
                target_lang: s.target_lang,
                glossary: s.glossary,
                options: { ...(s.options ?? {}) },
            };
        },
        hasCredential: () => settingsStore.hasCredential(),
        onNeedAuth: () => setRefsOpen(true),
    });

    const translatableRefs = (): RefItem[] =>
        store
            .citeIndex()
            .entries()
            .flatMap((entry) => {
                const id = entry.arxivId ?? store.citeMeta(entry.key)?.arxivId;
                return id ? [{ arxivId: id, entry }] : [];
            });

    const translateEntry = (
        e: Pick<BibEntry, "arxivId"> & { key?: string },
    ): Promise<CiteSubmitOutcome | undefined> => {
        const id =
            e.arxivId ?? (e.key ? store.citeMeta(e.key)?.arxivId : undefined);
        if (!id) return Promise.resolve(undefined);
        return ct.submit(id);
    };

    reg.register({
        id: "cite.translate",
        title: "menu.cite.translate",
        sec: "cite",
        when: "cite.targetKind == 'bib' && cite.arxivId",
        run: (c) => {
            const id = c.hit.cite.arxivId;
            if (id) return ct.submit(id).then(() => undefined);
            return undefined;
        },
    });
    reg.register({
        id: "cite.refsAll",
        title: "menu.cite.refsAll",
        sec: "cite",
        when: "cite.targetKind == 'bib'",
        run: () => {
            setRefsOpen(true);
        },
    });

    // ---------- copy-latex（接入 api.taskLatex + 声明式 LatexCard） ----------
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

    // ---------- 命中快照 + 依赖面 ----------
    let barApi: FloatBarApi | null = null;
    let barCtx: CmdCtx | null = null;

    const chunkText = (key: string, lang: PaneSide): string | null => {
        const row = (store.dual()?.chunks ?? []).find(
            (c) => String(c.seq) === key || c.chunk_id === key,
        );
        if (row) {
            const raw = lang === "en" ? row.en : row.zh;
            return raw?.trim() || null;
        }
        const body = store.bodyOf(lang === "en" ? "original" : "translated");
        const sel = `[data-chunk="${key.replace(/(["\\])/g, "\\$1")}"]`;
        return body?.querySelector(sel)?.textContent?.trim() || null;
    };

    const zhUntranslated = (key: string): boolean => {
        const row = (store.dual()?.chunks ?? []).find(
            (c) => String(c.seq) === key || c.chunk_id === key,
        );
        return row ? chunkUntranslated(row) : false;
    };

    const destsOfHit = (target: Element | null) => {
        const raw = target?.closest(".pane")?.getAttribute("data-side");
        const side: DocId = raw === "translated" ? "translated" : "original";
        const h = store.handles()[side];
        return h && "dests" in h ? h.dests?.() : undefined;
    };

    const snap = (target: Element | null): HitCtx => {
        const bodies: Element[] = [];
        for (const s of ["original", "translated"] as const) {
            const b = store.bodyOf(s);
            if (b) bodies.push(b);
        }
        const extra = target?.closest?.(
            ".pane-html-body, .textLayer, .pane-body",
        );
        if (extra && !bodies.includes(extra)) bodies.push(extra);
        const hit = snapshotHit(target, undefined, {
            bodies: bodies.length ? bodies : undefined,
            seqOf: store.seqOf(),
            pending: store.retxPending,
            chunkText,
            zhUntranslated,
            citeIndex: store.citeIndex(),
            dests: destsOfHit(target),
            caps: { discover: true, linkScheme: true },
        });
        const side = store.sideOfHit(hit);
        const h = store.handles()[side];
        hit.caps.navBack = nav.navStacks[side].canBack();
        hit.caps.navFwd = nav.navStacks[side].canFwd();
        hit.caps.findInPane = !!h && "openFind" in h;
        hit.caps.retx = store.canRetranslate() && hit.view === "html";
        return hit;
    };

    const depsFor = (hit: HitCtx): CmdDeps => {
        const staticSide = store.sideOfHit(hit);
        return {
            openFind: (q) => {
                const h = store.handles()[staticSide];
                if (h && "openFind" in h) h.openFind(q);
            },
            navBack: () => nav.navBack(staticSide),
            navFwd: () => nav.navFwd(staticSide),
            citeCard: () => openMenuCard(hit),
            citeJump: () => jumpToCite(hit),
            discoverOverview: (id) => api.discoverOverview(id),
            retranslate: (seq) => {
                void store.retranslateChunk(seq);
            },
            chunkText,
            chunkLink: (chunk) =>
                chunk.intSeq != null
                    ? `${window.location.origin}${window.location.pathname}#/reader/${store.taskId()}?seq=${chunk.intSeq}`
                    : null,
            toastOk: (m) => toast.ok(m),
            toastErr: (m) => toast.err(m),
        };
    };

    const selAnchorEl = (): Element | null => {
        const n = document.getSelection()?.anchorNode ?? null;
        if (!n) return null;
        return n.nodeType === 3 ? n.parentElement : (n as Element);
    };

    const barItemsFor = (_range: Range): FloatBarItem[] => {
        const aEl = selAnchorEl();
        if (!aEl?.closest?.(".pane, .live-pane")) {
            barCtx = null;
            return [];
        }
        const hit = snap(aEl);
        const cmd = makeCmdCtx(hit, depsFor(hit));
        barCtx = cmd;
        return reg
            .enabled(cmd)
            .filter((c) => c.bar)
            .slice(0, 5)
            .map((c) => ({
                id: c.id,
                label: cmdLabel(c),
                hint: c.keys?.[0],
            }));
    };

    const barAction = (id: string) => {
        const cmd = barCtx;
        if (!cmd) return;
        void reg
            .runUnchecked(id, cmd)
            .catch(() => toast.err(t.menu.actionFailed));
    };

    const barObserveEls = () => {
        const out: (Element | null)[] = [refs.panesEl() ?? null];
        for (const s of ["original", "translated"] as const) {
            try {
                out.push(store.handles()[s]?.el ?? null);
            } catch {
                out.push(null);
            }
        }
        return out;
    };

    const citeJumpLabel = (hit: HitCtx): string => {
        const name =
            hit.cite.targetKind === "bib"
                ? t.menu.cite.targetBib
                : hit.cite.targetKind === "figure"
                  ? t.menu.cite.targetFigure
                  : hit.cite.targetKind === "table"
                    ? t.menu.cite.targetTable
                    : hit.cite.targetKind === "equation"
                      ? t.menu.cite.targetEquation
                      : hit.cite.targetKind === "theorem"
                        ? t.menu.cite.targetTheorem
                        : hit.cite.targetKind === "section"
                          ? t.menu.cite.targetSection
                          : t.menu.cite.targetOther;
        return fmt(t.menu.cite.jumpTo, { target: name });
    };

    const ctxm = useContextMenu(
        (o) =>
            o.cmd
                ? menuItemsFor(reg, o.cmd, {
                      label: (c, cctx) =>
                          c.id === "cite.jump"
                              ? citeJumpLabel(cctx.hit)
                              : undefined,
                      onError: () => toast.err(t.menu.actionFailed),
                  })
                : [],
        {
            // Esc 由统一 EscStack 收单，避免零散 document capture Escape 监听
            handleEsc: false,
            snapshot: (e) => {
                const panes = refs.panesEl();
                if (!panes) return null;
                let target = e.target as Element | null;
                const inScope = (el: Element | null): el is Element =>
                    !!el && panes.contains(el);
                const altAnchor = () =>
                    document
                        .elementsFromPoint(e.clientX, e.clientY)
                        .find(
                            (el) =>
                                inScope(el) &&
                                el.matches(
                                    "section.linkAnnotation a[href^='#']",
                                ),
                        ) ?? null;
                if (!inScope(target)) target = altAnchor();
                if (!inScope(target) || target.closest(".guide")) return null;
                let hit = snap(target);
                if (target.closest(".pane-pdf") && !hit.cite.anchorEl) {
                    const alt = altAnchor();
                    if (alt && alt !== target) {
                        target = alt;
                        hit = snap(alt);
                    }
                }
                const cmd = makeCmdCtx(hit, depsFor(hit));
                if (!reg.visible(cmd).length) return null;
                return { hit, cmd, target };
            },
            bypass: (e) => e.shiftKey,
            onOpen: () => barApi?.refresh(),
            onClose: () => barApi?.refresh(),
        },
    );

    const runKeyCmd = (id: string) => {
        const hit = snap(selAnchorEl() ?? document.body);
        void reg
            .run(id, makeCmdCtx(hit, depsFor(hit)))
            .catch(() => toast.err(t.menu.actionFailed));
    };

    const openCiteAtFocus = () => {
        const hit = snap(document.activeElement);
        const cmd = makeCmdCtx(hit, depsFor(hit));
        if (hit.cite.cardFillable) void reg.run("cite.card", cmd);
        else void reg.run("cite.jump", cmd);
    };

    // ---------- 统一 EscStack（editor > cite > find > menu > info > help > sel） ----------
    const forEachEsc = (m: "escOpen" | "escClose", layer: string): boolean => {
        let any = false;
        for (const s of ["original", "translated"] as const) {
            const h = store.handles()[s] as
                | PaneHandle
                | DomPaneHandle
                | undefined;
            const fn = h?.[m];
            if (typeof fn !== "function") continue;
            const r = (fn as (layer: string) => unknown).call(h, layer);
            if (m === "escOpen") any = !!r || any;
        }
        return any;
    };

    const pdfjsAgg = () => {
        let armed = false;
        let selected = false;
        for (const s of ["original", "translated"] as const) {
            const st = (
                store.handles()[s] as PaneHandle | undefined
            )?.pdfjsState?.();
            if (st) {
                armed = armed || st.armed;
                selected = selected || st.selected;
            }
        }
        return { armed, selected };
    };

    const escStack = new EscStack();
    escStack.bind("editor", {
        isOpen: () => pdfjsAgg().selected,
        passive: true,
    });
    escStack.bind("cite", {
        isOpen: () =>
            menuCard() != null ||
            latexCard() != null ||
            refsOpen() ||
            forEachEsc("escOpen", "cite"),
        close: () => {
            if (menuCard() != null) {
                setMenuCard(null);
                return;
            }
            if (latexCard() != null) {
                setLatexCard(null);
                return;
            }
            if (refsOpen()) {
                if (refsDismiss) refsDismiss();
                else setRefsOpen(false);
                return;
            }
            forEachEsc("escClose", "cite");
        },
    });
    escStack.bind("find", {
        isOpen: () => forEachEsc("escOpen", "find"),
        close: () => forEachEsc("escClose", "find"),
    });
    escStack.bind("menu", {
        isOpen: () => ctxm.isOpen() || shareOpen(),
        close: () => {
            if (ctxm.isOpen()) ctxm.close();
            else {
                setShareOpen(false);
                refs.shareBtnEl()?.focus();
            }
        },
    });
    escStack.bind("info", {
        isOpen: () => forEachEsc("escOpen", "info"),
        close: () => forEachEsc("escClose", "info"),
    });
    escStack.bind("help", {
        isOpen: () => helpOpen(),
        close: () => setHelpOpen(false),
    });
    escStack.bind("sel", {
        isOpen: () => hasLiveSelection(document),
        close: () => collapseSelection(document),
    });

    const barSuppressed = () =>
        escStack.isOpen("menu") ||
        escStack.isOpen("cite") ||
        escStack.isOpen("help");

    const cursorSuppressed = () =>
        escStack.isOpen("menu") ||
        escStack.isOpen("cite") ||
        escStack.isOpen("find") ||
        escStack.isOpen("info") ||
        escStack.isOpen("help");

    // ---------- 句游标宿主（capture: true + unified EscStack，零晚期绑定） ----------
    const sents: Record<DocId, SentMark[]> = { original: [], translated: [] };
    const cursors: Partial<Record<DocId, Cursor>> = {};
    const segMOs = new Map<DocId, MutationObserver>();
    const segTimers = new Map<DocId, number>();

    const segSideOf = (side: DocId): SegSide =>
        side === "translated" ? "zh" : "en";

    const resegment = (side: DocId) => {
        const body = store.bodyOf(side);
        if (!body) return;
        for (const el of body.querySelectorAll(".sb")) el.remove();
        const marks = segmentDoc(body, segSideOf(side));
        sents[side].length = 0;
        sents[side].push(...marks);
    };

    const ensureCursor = (side: DocId) => {
        if (cursors[side] || !sents[side].length) return;
        const h = store.handles()[side];
        const body = store.bodyOf(side);
        if (!h || !body) return;
        cursors[side] = makeCursor({
            pane: h.el,
            body,
            sents: sents[side],
            otherSents: sents[other(side)],
            live: refs.liveEl() ?? null,
            variant: "roving",
            capture: true,
            suppressed: cursorSuppressed,
        });
    };

    const dropCursor = (side: DocId) => {
        cursors[side]?.dispose();
        delete cursors[side];
        sents[side].length = 0;
    };

    const rebuildCursor = (side: DocId) => {
        const cur = cursors[side];
        if (cur) {
            if (cur.state.mode !== "idle") cur.exit(false);
            cur.dispose();
            delete cursors[side];
        }
        ensureCursor(side);
    };

    const wireSelPane = (side: DocId) => {
        const body = store.bodyOf(side);
        if (!body) return;
        resegment(side);
        segMOs.get(side)?.disconnect();
        const mo = new MutationObserver(() => {
            window.clearTimeout(segTimers.get(side));
            segTimers.set(
                side,
                window.setTimeout(() => {
                    resegment(side);
                    rebuildCursor(side);
                }, 120),
            );
        });
        mo.observe(body, { childList: true });
        segMOs.set(side, mo);
        ensureCursor(side);
    };

    const unwireSelPane = (side: DocId) => {
        segMOs.get(side)?.disconnect();
        segMOs.delete(side);
        window.clearTimeout(segTimers.get(side));
        segTimers.delete(side);
        dropCursor(side);
    };

    // ---------- 键盘分发 + ⌘-Inspect + 公式点击委托 ----------
    const dispatchAction = (action: string) => {
        switch (action) {
            case "ui:find": {
                const h = store.handles()[store.active()];
                if (h && "openFind" in h) h.openFind();
                return;
            }
            case "ui:help":
                setHelpOpen((v) => !v);
                return;
            case "ui:sync":
                nav.setSync(!store.syncing());
                return;
            case "nav:back":
                nav.navBack(store.active());
                return;
            case "nav:fwd":
                nav.navFwd(store.active());
                return;
            case "page:-1":
                nav.stepPage(-1);
                return;
            case "page:+1":
                nav.stepPage(1);
                return;
            case "mode:1":
                nav.planModeChange("split");
                return;
            case "mode:2":
                nav.planModeChange("translated");
                return;
            case "mode:3":
                nav.planModeChange("original");
                return;
            case "mode:4":
                nav.planModeChange("guide");
                return;
            case "sel:copy":
                runKeyCmd("sel.copy");
                return;
            case "sel:lookup":
                runKeyCmd("sel.find");
                return;
            case "cite:open":
                openCiteAtFocus();
                return;
        }
    };

    onMount(() => {
        // 1. 公式点击委托（Alt+Click 直复制；Click 开声明式 LatexCard）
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

        // 2. 单一键盘分发器（绑定统一 EscStack）
        const keys = attachReaderKeys(
            {
                act: (kind, detail) => {
                    if (kind !== "dispatch") return;
                    const a = (detail as { action?: string } | undefined)
                        ?.action;
                    if (a) dispatchAction(a);
                },
                close: (layer) => {
                    if (layer === "find") forEachEsc("escClose", "find");
                },
                hasSelection: () => hasLiveSelection(document),
                onCite: (tgt) =>
                    !!(tgt as Element | null)?.closest?.(
                        "a[href^='#bib.'], a[href^='#cite.'], a.cite-ref, .ltx_cite",
                    ),
                pdfjs: pdfjsAgg,
            },
            { stack: escStack },
        );

        // 3. ⌘-Inspect 修饰键检视层（按下 accel 时按需预热 pdfDestIndex）
        const insp = attachInspect({
            rootEl: () => refs.panesEl(),
            handleOf: (side) =>
                store.handles()[side] as InspectHandle | undefined,
            pdfjsArmed: (side) =>
                (store.handles()[side] as PaneHandle | undefined)?.pdfjsState?.()
                    .armed ?? false,
            anyPdfjsArmed: () => pdfjsAgg().armed,
            hasLiveSelection: () => hasLiveSelection(document),
            mirror: (dst, dest) => nav.mirrorTo(dst, dest, 2, nav.nextNavPair()),
        });

        onCleanup(() => {
            document.removeEventListener("click", onDocClick);
            keys.dispose();
            insp.dispose();
        });
    });

    onCleanup(() => {
        for (const s of ["original", "translated"] as const) unwireSelPane(s);
    });

    return {
        reg,
        escStack,
        helpOpen,
        setHelpOpen,
        shareOpen,
        setShareOpen,
        refsOpen,
        setRefsOpen,
        setRefsDismiss,
        menuCard,
        setMenuCard,
        latexCard,
        setLatexCard,
        copiedCharsMsg,
        citeEntryOf,
        citeKeyOf,
        citeKeepPayload,
        jumpToCite,
        ct,
        refsTotal: () => store.citeIndex().size,
        refsCount: () => translatableRefs().length,
        translateEntry,
        refsPanelProps: () => ({
            entries: store.citeIndex().entries(),
            meta: store.citeMeta,
            ct,
            dismissRef: setRefsDismiss,
        }),
        ctxm,
        barItemsFor,
        barAction,
        barObserveEls,
        barSuppressed,
        barApiRef: (a: FloatBarApi | null) => {
            barApi = a;
        },
        wireSelPane,
        unwireSelPane,
    };
}

export type CommandBus = ReturnType<typeof createCommandBus>;
