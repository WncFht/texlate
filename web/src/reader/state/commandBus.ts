// state/commandBus —— 命令总线、单一 EscStack、FloatBar、cite-translate
// 编排（Strict DAG 第 3 层，仅依赖 readerStore + navController）。
//
// 拆分后职责：
//   - ⌘-Inspect → cmd/inspect.ts (attachInspect)
//   - copy-latex + 公式卡委托 → state/copyLatexHost.ts (createCopyLatexHost)
//   - 句游标宿主 → cmd/cursor.ts (createCursorHost)
//   - 本模块聚焦命令注册、命中快照（O(1) dualBySeq 索引）、EscStack 与键盘分发。

import {
    createEffect,
    createMemo,
    createSignal,
    onCleanup,
    onMount,
} from "solid-js";
import { api, type DualChunk, type KeptRef } from "../../api/client";
import { isArxivHref, isSameArxiv, parseArxivId } from "../../arxivId";
import { refViewOf } from "../../library";
import { settingsStore } from "../../stores/settings";
import { taskStore } from "../../stores/tasks";
import { toast } from "../../stores/toastStore";
import { hrefOf, navigate } from "../../router";
import { t } from "../../i18n";
import { other, type Pos } from "../logic/alignment";
import { cleanPdfCopyText, unmaskPlainChunk } from "../logic/cleanCopyText";
import { chunkUntranslated } from "../logic/markdown";
import { capturePos } from "../logic/sync";
import { resolveGeomapMath } from "../cite/copyLatex";
import type { PagePoint } from "../pdf/pdfSentOverlay";
import type { BibEntry } from "../cite/citations";
import {
    createCiteTranslate,
    type CiteSubmitOutcome,
} from "../cite/citeTranslate";
import {
    cleanChunkElText,
    cmdLabel,
    makeCmdCtx,
    registerCommands,
    Registry,
    type CmdCtx,
    type CmdDeps,
} from "../cmd/commands";
import {
    collapseSelection,
    hasLiveSelection,
    snapshotHit,
    type HitCtx,
    type PaneSide,
} from "../cmd/hitContext";
import { attachReaderKeys, EscStack } from "../cmd/keymap";
import { createCursorHost } from "../cmd/cursor";
import { attachInspect, type InspectHandle } from "../cmd/inspect";
import type { FloatBarItem } from "../chrome/FloatBar";
import {
    attachHoverCard,
    type HoverCardCtl,
    type RectLike,
} from "../cards/PopoverCard";
import type { PaneHandle } from "../pdf/pdfAnchors";
import type { DomPaneHandle } from "../panes/DomPane";
import {
    setPdfFindScrollSuppressed,
    type FindQuerySeed,
} from "../panes/PdfChrome";
import { createCopyLatexHost, type LatexCardState } from "./copyLatexHost";
import type { ReaderStore } from "./readerStore";
import type { NavController } from "./navController";

export type { LatexCardState } from "./copyLatexHost";

const ZOOM_STEPS = [50, 75, 100, 125, 150, 200] as const;

type ZoomHandle = {
    session?: { viewer?: { currentScale?: number } } | null;
};

/** 解析当前缩放百分比：显式百分比直读，相对模式优先读取活动 PDF 窗格实时 scale。 */
export function resolveZoomPercent(
    raw: string,
    handle: ZoomHandle | null | undefined,
): number {
    if (raw.endsWith("%")) {
        const n = Number(raw.slice(0, -1));
        if (Number.isFinite(n) && n > 0) return n;
    }
    const scale = handle?.session?.viewer?.currentScale;
    if (typeof scale === "number" && Number.isFinite(scale) && scale > 0) {
        return Math.round(scale * 100);
    }
    return 100;
}

/** 按预设档位单步缩放；已在档位极值之外时返回 null，避免反向跳变。 */
export function stepZoomPercent(cur: number, dir: 1 | -1): number | null {
    if (dir > 0) return ZOOM_STEPS.find((s) => s > cur) ?? null;
    for (let i = ZOOM_STEPS.length - 1; i >= 0; i--) {
        if (ZOOM_STEPS[i]! < cur) return ZOOM_STEPS[i]!;
    }
    return null;
}

export function createCommandBus(
    store: ReaderStore,
    nav: NavController,
    refs: {
        panesEl(): HTMLDivElement | undefined;
        liveEl(): HTMLDivElement | undefined;
        shareBtnEl(): HTMLButtonElement | undefined;
        statsBtnEl?(): HTMLButtonElement | undefined;
    },
) {
    // ---------- 浮层状态（全部接入下方单一 EscStack） ----------
    const [helpOpen, setHelpOpen] = createSignal(false);
    const [rawShareOpen, setRawShareOpen] = createSignal(false);
    const [rawStatsOpen, setRawStatsOpen] = createSignal(false);
    const shareOpen = rawShareOpen;
    const statsOpen = rawStatsOpen;
    // 分享与统计弹层共用右上角锚位，打开其一时自动收起另一弹层
    const setShareOpen = (v: boolean | ((prev: boolean) => boolean)) => {
        const next = typeof v === "function" ? v(rawShareOpen()) : v;
        if (next) setRawStatsOpen(false);
        setRawShareOpen(next);
    };
    const setStatsOpen = (v: boolean | ((prev: boolean) => boolean)) => {
        const next = typeof v === "function" ? v(rawStatsOpen()) : v;
        if (next) setRawShareOpen(false);
        setRawStatsOpen(next);
    };
    const [refsOpen, setRawRefsOpen] = createSignal(false);
    const setRefsOpen = (v: boolean | ((prev: boolean) => boolean)) => {
        const next = typeof v === "function" ? v(refsOpen()) : v;
        if (next) store.setWantSecondary(true);
        setRawRefsOpen(next);
    };
    const [findOpen, setFindOpen] = createSignal(false);
    const [findSeed, setFindSeed] = createSignal<FindQuerySeed | null>(null);
    let findSeedSeq = 0;
    let findInputEl: HTMLInputElement | undefined;
    let findReturnFocus: HTMLElement | null = null;
    const [menuCard, setRawMenuCard] = createSignal<{
        rect: DOMRect;
        hit: HitCtx;
    } | null>(null);
    const [latexCard, setRawLatexCard] = createSignal<LatexCardState | null>(
        null,
    );
    const [arxivCard, setRawArxivCard] = createSignal<{
        id: string;
        rect: RectLike;
    } | null>(null);
    let arxivHoverCtl: HoverCardCtl | null = null;
    const closeArxivCard = () => {
        if (arxivHoverCtl) arxivHoverCtl.close(false);
        else setRawArxivCard(null);
    };
    // 三类弹层卡统一互斥：打开任一时自动收起另外两张
    const setMenuCard = (v: { rect: DOMRect; hit: HitCtx } | null) => {
        if (v != null) {
            setRawLatexCard(null);
            closeArxivCard();
        }
        setRawMenuCard(v);
    };
    const setLatexCard = (v: LatexCardState | null) => {
        if (v != null) {
            setRawMenuCard(null);
            closeArxivCard();
        }
        setRawLatexCard(v);
    };
    const setArxivCard = (v: { id: string; rect: RectLike } | null) => {
        if (v != null) {
            setRawMenuCard(null);
            setRawLatexCard(null);
        }
        setRawArxivCard(v);
    };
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
        ensureCredential: async () => {
            if (
                !settingsStore.loaded() &&
                settingsStore.hasCredential() === undefined
            ) {
                await settingsStore.refresh();
            }
        },
        onNeedAuth: () =>
            toast.err(t.citeTran.toastAuth, {
                action: { label: t.nav.settings, href: "#/settings" },
            }),
    });

    const refsCount = (): number => {
        let n = 0;
        for (const entry of store.citeIndex().entries()) {
            if (entry.arxivId ?? store.citeMeta(entry.key)?.arxivId) n++;
        }
        return n;
    };

    const translateEntry = (
        e: Pick<BibEntry, "arxivId"> & { key?: string },
    ): Promise<CiteSubmitOutcome | undefined> => {
        const id =
            e.arxivId ?? (e.key ? store.citeMeta(e.key)?.arxivId : undefined);
        if (!id) return Promise.resolve(undefined);
        return ct.submit(id);
    };

    const arxivBarLabel = (id: string): string => {
        const row = taskStore.taskByArxiv(id);
        const v = refViewOf(row, row ? taskStore.live(row.task_id) : undefined);
        switch (v.phase) {
            case "queued":
                return `${t.cite.queued}… · ${id}`;
            case "running":
                return v.pct > 0
                    ? `${t.cite.translating} ${Math.round(v.pct)}% · ${id}`
                    : `${t.cite.translating} · ${id}`;
            case "done":
                return `${t.cite.openZh} ${id}`;
            case "failed":
                return `${t.cite.retryRef} ${id}`;
            case "needsAuth":
                return `${t.citeTran.authKeyCta} · ${id}`;
            default:
                return `${t.cite.translate} ${id}`;
        }
    };

    reg.register({
        id: "sel.arxiv",
        title: "cite.translate",
        sec: "sel",
        bar: true,
        when: "sel.arxivId",
        run: async (c) => {
            const id = c.hit.sel.arxivId;
            if (!id) return;
            const row = taskStore.taskByArxiv(id);
            const v = refViewOf(
                row,
                row ? taskStore.live(row.task_id) : undefined,
            );
            if (v.phase === "idle") {
                await ct.submit(id);
            } else if (v.phase === "failed" && v.taskId) {
                const res = await api.retry(v.taskId);
                taskStore.resetLive(v.taskId, { pin: false });
                taskStore.patch(v.taskId, {
                    status: res.status,
                    stage: undefined,
                    message: undefined,
                    error: null,
                    progress: 0,
                });
            } else if (v.taskId) {
                navigate(hrefOf({ page: "reader", taskId: v.taskId }));
            }
        },
    });

    // ---------- copy-latex 宿主 ----------
    const dualBySeq = createMemo(() => {
        const m = new Map<string, DualChunk>();
        for (const c of store.dual()?.chunks ?? []) {
            m.set(String(c.seq), c);
            if (c.chunk_id) m.set(c.chunk_id, c);
        }
        return m;
    });

    const copyLatex = createCopyLatexHost({
        store,
        reg,
        setLatexCard,
        chunkOf: (key) => dualBySeq().get(key),
    });

    // ---------- 命中快照 + O(1) dualBySeq 索引 + 依赖面 ----------
    let barCtx: CmdCtx | null = null;

    const chunkText = (key: string, lang: PaneSide): string | null => {
        const row = dualBySeq().get(key);
        if (row) {
            const raw = lang === "en" ? row.en : row.zh;
            if (!raw?.trim()) return null;
            return unmaskPlainChunk(raw, row.ph) || null;
        }
        const body = store.bodyOf(lang === "en" ? "original" : "translated");
        const sel = `[data-chunk="${key.replace(/(["\\])/g, "\\$1")}"]`;
        const el = body?.querySelector(sel);
        return el ? cleanChunkElText(el) : null;
    };

    const zhUntranslated = (key: string): boolean => {
        const row = dualBySeq().get(key);
        return row ? chunkUntranslated(row) : false;
    };

    const openFind = (query?: string) => {
        if (store.mode() === "guide") return;
        store.setWantSecondary(true);
        const curActive = document.activeElement;
        if (
            curActive instanceof HTMLElement &&
            !curActive.closest(".findbar")
        ) {
            findReturnFocus = curActive;
        }
        if (query != null) {
            setFindSeed({ text: query, seq: ++findSeedSeq });
        }
        setFindOpen(true);
        queueMicrotask(() => {
            findInputEl?.focus();
            if (query != null || (findInputEl && findInputEl.value)) {
                findInputEl?.select();
            }
        });
    };

    const closeFind = () => {
        if (!findOpen()) return;
        setFindOpen(false);
        for (const side of ["original", "translated"] as const) {
            const h = store.handles()[side];
            if (!h || !("session" in h) || !h.session) continue;
            h.session.eventBus.dispatch("findbarclose", {});
            setPdfFindScrollSuppressed(h.session.findController, false);
        }
        const back = findReturnFocus;
        findReturnFocus = null;
        if (back && back !== document.body && back.isConnected) {
            back.focus();
        } else {
            try {
                store.handles()[store.active()]?.el?.focus();
            } catch {
                /* 窗格已卸载 */
            }
        }
    };

    const snap = (
        target: Element | null,
        pdfPos?: Pos | null,
        pdfPoint?: PagePoint | null,
    ): HitCtx => {
        const bodies: Element[] = [];
        for (const s of ["original", "translated"] as const) {
            const b = store.bodyOf(s);
            if (b) bodies.push(b);
        }
        const extra = target?.closest?.(
            ".pane-html-body, .textLayer, .pane-body",
        );
        if (extra && !bodies.includes(extra)) bodies.push(extra);
        const rawSide = target?.closest(".pane")?.getAttribute("data-side");
        const handle =
            store.handles()[
                rawSide === "translated" ? "translated" : "original"
            ];
        const pdf = handle && "session" in handle ? handle : undefined;
        const seqIndex =
            rawSide === "translated"
                ? store.seqIndexZh()
                : rawSide === "original"
                  ? store.seqIndexEn()
                  : undefined;
        const hit = snapshotHit(target, undefined, {
            bodies: bodies.length ? bodies : undefined,
            seqOf: store.seqOf(),
            seqIndex,
            pdfPos,
            pending: store.retxPending,
            chunkText,
            zhUntranslated,
            citeIndex: store.citeIndex(),
            currentArxivId: store.task()?.arxiv_id ?? null,
            dests: pdf?.dests?.(),
            normalizePdfText: pdf?.session
                ? (raw) =>
                      cleanPdfCopyText(pdf.session!.normalizeSelectionText(raw))
                : cleanPdfCopyText,
            caps: { discover: true, linkScheme: true },
        });
        if (hit.view === "pdf" && pdfPoint) {
            const gm = resolveGeomapMath(
                store.sentmapIndex(),
                (seq) => dualBySeq().get(String(seq)),
                hit.paneSide === "zh" ? "zh" : "en",
                pdfPoint,
            );
            if (gm) hit.math.tex = gm.tex.tex;
        } else if (hit.view !== "pdf" && hit.math.el) {
            const phEl = hit.math.el.closest("[data-ph]");
            const key = phEl?.getAttribute("data-ph")?.trim();
            const chunkKey = phEl
                ?.closest("[data-chunk]")
                ?.getAttribute("data-chunk");
            const phTex =
                key && chunkKey
                    ? dualBySeq().get(chunkKey)?.ph?.[key]?.trim()
                    : undefined;
            if (phTex) hit.math.tex = phTex;
        }
        hit.caps.navBack = nav.navStack.canBack();
        hit.caps.navFwd = nav.navStack.canFwd();
        hit.caps.findInPane = store.mode() !== "guide";
        hit.caps.retx =
            store.canRetranslate() &&
            (hit.view === "html" || hit.view === "pdf" || hit.view === "dom");
        return hit;
    };

    const depsFor = (hit: HitCtx): CmdDeps => {
        return {
            openFind: (q) => openFind(q),
            citeCard: () => openMenuCard(hit),
            citeJump: () => jumpToCite(hit),
            retranslate: (seq) => {
                void store.retranslateChunk(seq);
            },
            chunkText,
            toastOk: (m) => toast.ok(m),
            toastErr: (m) => toast.err(m),
        };
    };

    const selAnchorEl = (): Element | null => {
        const n = document.getSelection()?.anchorNode ?? null;
        if (!n) return null;
        return n.nodeType === 3 ? n.parentElement : (n as Element);
    };

    const BAR_ORDER = [
        "sel.arxiv",
        "sel.copy",
        "sel.copyPair",
        "sel.copyTex",
        "sel.find",
        "chunk.retx",
    ] as const;
    const BAR_ORDER_IDX = new Map<string, number>(
        BAR_ORDER.map((id, i) => [id, i]),
    );
    const ARXIV_BAR_ALLOW = new Set(["sel.arxiv", "sel.copy", "sel.find"]);

    const barTitleOf = (id: string): string | undefined => {
        if (id === "sel.copyPair") return t.menu.sel.copyPairTip;
        if (id === "sel.copyTex") return t.menu.sel.copyTexTip;
        if (id === "chunk.retx") return t.menu.chunk.retxTip;
        return undefined;
    };

    const barItemsFor = (_range: Range): FloatBarItem[] => {
        const aEl = selAnchorEl();
        if (!aEl?.closest?.(".pane")) {
            barCtx = null;
            return [];
        }
        const hit = snap(aEl);
        const cmd = makeCmdCtx(hit, depsFor(hit));
        barCtx = cmd;
        const enabled = reg.enabled(cmd).filter((c) => c.bar);
        const items = hit.sel.arxivId
            ? enabled.filter((c) => ARXIV_BAR_ALLOW.has(c.id))
            : enabled;
        items.sort(
            (a, b) =>
                (BAR_ORDER_IDX.get(a.id) ?? 99) -
                (BAR_ORDER_IDX.get(b.id) ?? 99),
        );
        return items.slice(0, 5).map((c) => ({
            id: c.id,
            label:
                c.id === "sel.arxiv" && hit.sel.arxivId
                    ? arxivBarLabel(hit.sel.arxivId)
                    : cmdLabel(c),
            hint: c.keys?.[0],
            title: barTitleOf(c.id),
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
            if (!store.paneVisible(s)) continue;
            const h = store.handles()[s] as
                PaneHandle | DomPaneHandle | undefined;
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
            if (!store.paneVisible(s)) continue;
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
    escStack.bind("lightbox", {
        isOpen: () =>
            forEachEsc("escOpen", "lightbox") ||
            document.querySelector(".fig-lightbox") != null,
        close: () => {
            forEachEsc("escClose", "lightbox");
        },
    });
    escStack.bind("editor", {
        isOpen: () => pdfjsAgg().selected,
        passive: true,
    });
    escStack.bind("cite", {
        isOpen: () =>
            menuCard() != null ||
            latexCard() != null ||
            arxivCard() != null ||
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
            if (arxivCard() != null) {
                arxivHoverCtl?.close(true);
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
        isOpen: () => findOpen() || forEachEsc("escOpen", "find"),
        close: () => {
            if (findOpen()) {
                closeFind();
                return;
            }
            forEachEsc("escClose", "find");
        },
    });
    escStack.bind("menu", {
        isOpen: () => shareOpen() || statsOpen(),
        close: () => {
            if (shareOpen()) {
                setShareOpen(false);
                refs.shareBtnEl()?.focus();
            } else {
                setStatsOpen(false);
                refs.statsBtnEl?.()?.focus();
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
        escStack.isOpen("lightbox") ||
        escStack.isOpen("menu") ||
        escStack.isOpen("cite") ||
        escStack.isOpen("help");

    const cursorSuppressed = () =>
        escStack.isOpen("lightbox") ||
        escStack.isOpen("menu") ||
        escStack.isOpen("cite") ||
        escStack.isOpen("find") ||
        escStack.isOpen("info") ||
        escStack.isOpen("help");

    // ---------- 句游标宿主（DOM 走哨兵分句，PDF 直读 SentMapIndex） ----------
    const dualChunkOf = (seq: number): DualChunk | undefined =>
        dualBySeq().get(String(seq));

    const cursorHost = createCursorHost({
        bodyOf: store.bodyOf,
        paneOf: (side) => {
            try {
                return store.handles()[side]?.el;
            } catch {
                return undefined;
            }
        },
        pdfOf: (side) => {
            const h = store.handles()[side];
            if (!h || ("bodyEl" in h && typeof h.bodyEl === "function")) {
                return null;
            }
            const pdf = h as PaneHandle;
            if (!pdf.sentOverlay) return null;
            try {
                return {
                    pane: pdf.el,
                    overlay: pdf.sentOverlay,
                    destIndex: pdf.destIndex,
                    pageOf: () => pdf.pageNumber(),
                    jumpPos: (pos, vf) => pdf.jump(pos, vf),
                };
            } catch {
                return null;
            }
        },
        sentmapIndex: () => store.sentmapIndex(),
        dualChunkOf,
        liveEl: () => refs.liveEl() ?? null,
        suppressed: cursorSuppressed,
    });

    // sentmap.json 异步到达或 preserveReading 重载时自动同步 PDF 句游标
    createEffect(() => {
        store.sentmapIndex();
        cursorHost.syncSentmap();
    });

    // 外部 arXiv 链接统一悬浮卡（复用 PopoverCard + RefTaskChip）
    createEffect(() => {
        const el = refs.panesEl();
        if (!el) {
            arxivHoverCtl = null;
            setArxivCard(null);
            return;
        }
        const openArxivCard = (
            id: string,
            trigger: Element,
            via?: "hover" | "tap" | "focus",
        ) => {
            if (
                via === "hover" &&
                (menuCard() != null || latexCard() != null)
            ) {
                return;
            }
            setArxivCard({
                id,
                rect:
                    trigger.getClientRects()[0] ??
                    trigger.getBoundingClientRect(),
            });
        };
        const ctl = attachHoverCard<string>({
            surfaceEl: el,
            hostEl: el,
            scrollEl: el,
            cardSel: ".reader-pop",
            focusableInCardSel: ".reader-pop button, .reader-pop a[href]",
            isOpen: () => arxivCard() != null,
            resolve(target, via) {
                if (
                    via === "hover" &&
                    (menuCard() != null || latexCard() != null)
                ) {
                    return null;
                }
                const a = (target as Element | null)?.closest?.(
                    ".pane a[href]",
                );
                if (!a || !el.contains(a)) return null;
                const href = (a.getAttribute("href") ?? "").trim();
                if (!href || !isArxivHref(href)) return null;
                const id = parseArxivId(href);
                if (!id || isSameArxiv(id, store.task()?.arxiv_id)) return null;
                return { key: a, payload: id };
            },
            onOpen: openArxivCard,
            onClose: () => setArxivCard(null),
            onClick(e, isTouch, hit) {
                if (!hit) return false;
                const plainLeft =
                    e.button === 0 &&
                    !e.metaKey &&
                    !e.ctrlKey &&
                    !e.shiftKey &&
                    !e.altKey;
                const sel = document.getSelection();
                if ((isTouch || plainLeft) && (!sel || sel.isCollapsed)) {
                    e.preventDefault();
                    e.stopPropagation();
                    ctl.clearTimers();
                    ctl.markOpened(hit.key);
                    openArxivCard(hit.payload, hit.key);
                }
                return true;
            },
        });
        arxivHoverCtl = ctl;
        onCleanup(() => {
            ctl.dispose();
            if (arxivHoverCtl === ctl) arxivHoverCtl = null;
        });
    });

    // ---------- 键盘分发 + ⌘-Inspect + 公式点击委托 ----------
    const dispatchAction = (action: string) => {
        switch (action) {
            case "ui:find":
                openFind();
                return;
            case "ui:help":
                setHelpOpen((v) => !v);
                return;
            case "ui:sync":
                nav.setSync(!store.syncing());
                return;
            case "nav:back":
                nav.navBack();
                return;
            case "nav:fwd":
                nav.navFwd();
                return;
            case "page:-1":
                nav.stepPage(-1);
                return;
            case "page:+1":
                nav.stepPage(1);
                return;
            case "mode:1":
                nav.planModeChange("original");
                return;
            case "mode:2":
                nav.planModeChange("translated");
                return;
            case "mode:3":
                nav.planModeChange("split");
                return;
            case "mode:4":
                nav.planModeChange("guide");
                return;
            case "zoom:+":
            case "zoom:-": {
                const activeHandle = store.handles()[store.active()];
                const cur = resolveZoomPercent(
                    store.zoom(),
                    activeHandle && "session" in activeHandle
                        ? activeHandle
                        : null,
                );
                const next = stepZoomPercent(cur, action === "zoom:+" ? 1 : -1);
                if (next != null) nav.applyZoom(`${next}%`);
                return;
            }
            case "zoom:reset":
                nav.applyZoom("page-width");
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
        const detachMath = copyLatex.attachMathClick();

        const keys = attachReaderKeys(
            {
                act: (kind, detail) => {
                    if (kind !== "dispatch") return;
                    const a = (detail as { action?: string } | undefined)
                        ?.action;
                    if (a) dispatchAction(a);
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

        const insp = attachInspect({
            rootEl: () => refs.panesEl(),
            handleOf: (side) =>
                store.handles()[side] as InspectHandle | undefined,
            pdfjsArmed: (side) =>
                (
                    store.handles()[side] as PaneHandle | undefined
                )?.pdfjsState?.().armed ?? false,
            anyPdfjsArmed: () => pdfjsAgg().armed,
            hasLiveSelection: () => hasLiveSelection(document),
            mirror: (dst, dest) =>
                nav.mirrorTo(dst, dest, 2, {
                    srcSide: other(dst),
                    source: "link",
                }),
            openMathAt: (el, side, x, y) =>
                copyLatex.openMathAt(el, side, x, y),
            hoverMathAt: (el, side, x, y) =>
                copyLatex.hoverMathAt(el, side, x, y),
            clearMathHover: () => copyLatex.clearMathHover(),
        });

        onCleanup(() => {
            detachMath();
            keys.dispose();
            insp.dispose();
        });
    });

    onCleanup(() => cursorHost.dispose());

    return {
        reg,
        escStack,
        helpOpen,
        setHelpOpen,
        shareOpen,
        setShareOpen,
        statsOpen,
        setStatsOpen,
        refsOpen,
        setRefsOpen,
        setRefsDismiss,
        findOpen,
        findSeed,
        setFindInputRef: (el: HTMLInputElement) => {
            findInputEl = el;
        },
        openFind,
        closeFind,
        menuCard,
        setMenuCard,
        latexCard,
        setLatexCard,
        arxivCard,
        closeArxivCard,
        arxivCardEnter: () => arxivHoverCtl?.cardEnter(),
        arxivCardLeave: () => arxivHoverCtl?.cardLeave(),
        copiedCharsMsg: copyLatex.copiedCharsMsg,
        citeEntryOf,
        citeKeyOf,
        citeKeepPayload,
        jumpToCite,
        ct,
        refsTotal: () => store.citeIndex().size,
        refsCount,
        translateEntry,
        refsPanelProps: () => ({
            entries: store.citeIndex().entries(),
            meta: store.citeMeta,
            ct,
            dismissRef: setRefsDismiss,
        }),
        barItemsFor,
        barAction,
        barObserveEls,
        barSuppressed,
        wireSelPane: cursorHost.wire,
        unwireSelPane: cursorHost.unwire,
    };
}

export type CommandBus = ReturnType<typeof createCommandBus>;
