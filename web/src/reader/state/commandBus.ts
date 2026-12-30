// state/commandBus —— 命令总线、FloatBar、cite-translate 与快捷键编排
// （Strict DAG 第 4 层：readerStore → overlayHost → navController → commandBus）。
// 所有浮层信号与 EscStack 均归 overlayHost 单源托管，本模块零重复弹层信号。

import { createEffect, createSignal, onCleanup, onMount } from "solid-js";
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
import { attachReaderKeys } from "../cmd/keymap";
import { createCursorHost } from "../cmd/cursor";
import { attachInspect } from "../cmd/inspect";
import type { FloatBarItem } from "../chrome/FloatBar";
import { attachHoverCard, type HoverCardCtl } from "../cards/PopoverCard";
import {
    setPdfFindScrollSuppressed,
    type FindQuerySeed,
} from "../panes/PdfChrome";
import { createCopyLatexHost } from "./copyLatexHost";
import type { OverlayHost } from "./overlayHost";
import type { ReaderStore } from "./readerStore";
import type { NavController } from "./navController";

import {
    resolveZoomPercent,
    stepZoomPercent,
    ZOOM_MAX,
    ZOOM_MIN,
    ZOOM_STEPS,
} from "../logic/pinchZoom";

export type { LatexCardState } from "./copyLatexHost";
export { resolveZoomPercent, stepZoomPercent, ZOOM_MAX, ZOOM_MIN, ZOOM_STEPS };

export function createCommandBus(
    store: ReaderStore,
    nav: NavController,
    overlay: OverlayHost,
    refs: {
        panesEl(): HTMLDivElement | undefined;
        liveEl(): HTMLDivElement | undefined;
    },
) {
    const [findSeed, setFindSeed] = createSignal<FindQuerySeed | null>(null);
    let findSeedSeq = 0;
    let findInputEl: HTMLInputElement | undefined;
    let findReturnFocus: HTMLElement | null = null;
    let arxivHoverCtl: HoverCardCtl | null = null;

    const closeArxivCard = () => {
        overlay.closeCardIf("arxiv", false);
    };

    // ---------- 命令注册表 ----------
    const reg = new Registry<CmdCtx>();
    registerCommands(reg);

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
        if (h.kind === "dom") {
            h.jumpAnchor(id);
            return;
        }
        if (h.kind === "pdf") {
            const ls = h.session?.linkService;
            if (ls) {
                void ls.goToDestination(id);
                return;
            }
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
        const key = citeKeyOf(hit.cite);
        const base = citeEntryOf(hit.cite);
        const entry: BibEntry = citeLookup(hit.cite.bibkey) ?? {
            key,
            order: 0,
            label: base.label,
            text: base.text,
            arxivId: base.arxivId,
            doi: base.doi,
        };
        overlay.setCard({
            kind: "cite",
            side: store.sideOfHit(hit),
            rect,
            dest: hit.cite.targetId ?? undefined,
            entry,
            keepKey: key,
            onJump: () => {
                overlay.closeCard();
                jumpToCite(hit);
            },
        });
    };

    // ---------- cite-translate 编排 ----------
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
        when: (c) => !!c.hit.sel.arxivId,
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
                taskStore.patchCore(v.taskId, {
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
    const copyLatex = createCopyLatexHost({
        store,
        reg,
        setLatexCard: (v) =>
            v
                ? overlay.setCard({ kind: "latex", ...v })
                : overlay.closeCardIf("latex"),
        chunkOf: (key) => store.dualByKey().get(key),
        hasOpenCard: () => overlay.hasOpenCard(),
    });

    // ---------- 查找开关 ----------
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
        overlay.setFindOpen(true);
        queueMicrotask(() => {
            findInputEl?.focus();
            if (query != null || (findInputEl && findInputEl.value)) {
                findInputEl?.select();
            }
        });
    };

    const closeFind = () => {
        if (!overlay.findOpen()) return;
        overlay.setFindOpen(false);
        for (const side of ["original", "translated"] as const) {
            const h = store.handles()[side];
            if (h?.kind !== "pdf" || !h.session) continue;
            h.session.eventBus.dispatch("findbarclose", {});
            setPdfFindScrollSuppressed(h.session.findController, false);
        }
        const back = findReturnFocus;
        findReturnFocus = null;
        if (back && back !== document.body && back.isConnected) {
            back.focus();
        } else {
            store.handles()[store.active()]?.el?.focus();
        }
    };

    overlay.setHooks({
        onOpenRefs: () => store.setWantSecondary(true),
        onCloseFind: closeFind,
    });

    // ---------- 命中快照 + 依赖面 ----------
    let barCtx: CmdCtx | null = null;

    const chunkText = (key: string, lang: PaneSide): string | null => {
        const row = store.dualByKey().get(key);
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
        const pdf = handle?.kind === "pdf" ? handle : undefined;
        const seqIndex =
            rawSide === "translated"
                ? store.seqIndexZh()
                : rawSide === "original"
                  ? store.seqIndexEn()
                  : undefined;
        const hit = snapshotHit(target, undefined, {
            bodies: bodies.length ? bodies : undefined,
            seqOf: (key) => store.dualByKey().get(key)?.seq ?? null,
            seqIndex,
            pdfPos,
            pending: store.retxPending,
            chunkText,
            citeIndex: store.citeIndex(),
            currentArxivId: store.core()?.arxiv_id ?? null,
            dests: pdf?.dests(),
            normalizePdfText: pdf?.session
                ? (raw) =>
                      cleanPdfCopyText(pdf.session!.normalizeSelectionText(raw))
                : cleanPdfCopyText,
            caps: { discover: true },
        });
        if (hit.view === "pdf" && pdfPoint) {
            const gm = resolveGeomapMath(
                store.sentmapIndex(),
                (seq) => store.dualByKey().get(String(seq)),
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
                    ? store.dualByKey().get(chunkKey)?.ph?.[key]?.trim()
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

    const depsFor = (hit: HitCtx): CmdDeps => ({
        openFind: (q) => openFind(q),
        citeCard: () => openMenuCard(hit),
        citeJump: () => jumpToCite(hit),
        retranslate: (seq) => {
            void store.retranslateChunk(seq);
        },
        chunkText,
        toastOk: (m) => toast.ok(m),
        toastErr: (m) => toast.err(m),
    });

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

    const barObserveEls = () => [
        refs.panesEl() ?? null,
        store.handles().original?.el ?? null,
        store.handles().translated?.el ?? null,
    ];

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

    // sel 层在命令总线绑定到同一 overlay.escStack
    const unbindSel = overlay.escStack.bind("sel", {
        isOpen: () => hasLiveSelection(document),
        close: () => collapseSelection(document),
    });

    const barSuppressed = () =>
        overlay.escStack.isOpen("lightbox") ||
        overlay.escStack.isOpen("card") ||
        overlay.escStack.isOpen("refs") ||
        overlay.escStack.isOpen("help");

    const cursorSuppressed = () => overlay.hasBlockingLayer();

    // ---------- 句游标宿主（DOM 走哨兵分句，PDF 单轨直读 SentMapIndex） ----------
    const dualChunkOf = (seq: number): DualChunk | undefined =>
        store.dualByKey().get(String(seq));

    const cursorHost = createCursorHost({
        bodyOf: store.bodyOf,
        paneOf: (side) => store.handles()[side]?.el ?? undefined,
        pdfOf: (side) => {
            const h = store.handles()[side];
            if (h?.kind !== "pdf" || !h.sentOverlay || !h.el) return null;
            return {
                pane: h.el,
                overlay: h.sentOverlay,
                pageOf: () => h.pageNumber(),
                jumpPos: (pos, vf) => h.jump(pos, vf),
            };
        },
        sentmapIndex: () => store.sentmapIndex(),
        dualChunkOf,
        liveEl: () => refs.liveEl() ?? null,
        suppressed: cursorSuppressed,
    });

    // 仅在游标已激活/挂载时响应 sentmapIndex 变更（未按 v 前绝不急切建索引）
    createEffect(() => {
        store.sentmapIndex();
        if (cursorHost.isActive()) cursorHost.syncSentmap();
    });

    // 外部 arXiv 链接统一悬浮卡（经 overlayHost 渲染）
    createEffect(() => {
        const el = refs.panesEl();
        if (!el) {
            arxivHoverCtl = null;
            if (overlay.activeCard()?.kind === "arxiv") overlay.closeCard();
            return;
        }
        const openArxivCard = (
            id: string,
            trigger: Element,
            via?: "hover" | "tap" | "focus",
        ) => {
            const cur = overlay.activeCard();
            if (via === "hover" && cur && cur.kind !== "arxiv") {
                return;
            }
            overlay.setCard({
                kind: "arxiv",
                id,
                rect:
                    trigger.getClientRects()[0] ??
                    trigger.getBoundingClientRect(),
                onCardEnter: () => arxivHoverCtl?.cardEnter(),
                onCardLeave: () => arxivHoverCtl?.cardLeave(),
                onClose: (rf) => arxivHoverCtl?.close(rf),
            });
        };
        const ctl = attachHoverCard<string>({
            surfaceEl: el,
            hostEl: el,
            scrollEl: el,
            cardSel: ".reader-pop",
            focusableInCardSel: ".reader-pop button, .reader-pop a[href]",
            isOpen: () => overlay.activeCard()?.kind === "arxiv",
            resolve(target, via) {
                const cur = overlay.activeCard();
                if (via === "hover" && cur && cur.kind !== "arxiv") {
                    return null;
                }
                const a = (target as Element | null)?.closest?.(
                    ".pane a[href]",
                );
                if (!a || !el.contains(a)) return null;
                const href = (a.getAttribute("href") ?? "").trim();
                if (!href || !isArxivHref(href)) return null;
                const id = parseArxivId(href);
                const curArxiv = store.core()?.arxiv_id;
                if (!id || isSameArxiv(id, curArxiv)) return null;
                return { key: a, payload: id };
            },
            onOpen: openArxivCard,
            onClose: () => {
                if (overlay.activeCard()?.kind === "arxiv") overlay.closeCard();
            },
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
                overlay.setHelpOpen((v) => !v);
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
                    activeHandle?.kind === "pdf" ? activeHandle : null,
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
            },
            { stack: overlay.escStack },
        );

        const insp = attachInspect({
            rootEl: () => refs.panesEl(),
            handleOf: (side) => store.handles()[side],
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

    onCleanup(() => {
        unbindSel();
        cursorHost.dispose();
    });

    return {
        reg,
        escStack: overlay.escStack,
        findSeed,
        setFindInputRef: (el: HTMLInputElement) => {
            findInputEl = el;
        },
        openFind,
        closeFind,
        closeArxivCard,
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
            dismissRef: overlay.setRefsDismiss,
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
