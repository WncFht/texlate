// state/commandBus —— 命令总线、FloatBar、cite-translate 与快捷键编排
// （Strict DAG 第 4 层：readerStore → overlayHost → navController → commandBus）。
// 所有浮层信号与 EscStack 均归 overlayHost 单源托管，本模块零重复弹层信号。

import { createEffect, createSignal, onCleanup, onMount } from "solid-js";
import { api, type DualChunk } from "../../api/client";
import {
    canonArxivKey,
    isArxivHref,
    isSameArxiv,
    parseArxivId,
} from "../../arxivId";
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
import { canonCiteKey, type BibEntry } from "../cite/citations";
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

    // ---------- 引用跳链 ----------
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

    const openCiteCardForHit = (hit: HitCtx) => {
        const a = hit.cite.anchorEl;
        if (!a) return;
        const side = store.sideOfHit(hit);
        const h = store.handles()[side];
        if (h?.openCiteCard?.(a)) return;
        const refKey = hit.cite.bibkey ?? hit.cite.targetId;
        if (!refKey) return;
        const rect = a.getClientRects()[0] ?? a.getBoundingClientRect();
        overlay.setCard({
            kind: "cite",
            side,
            via: "cmd",
            triggerEl: a,
            scrollEl: h?.el ?? null,
            rect,
            refKey,
            onJump: () => {
                overlay.closeCard();
                jumpToCite(hit);
            },
        });
    };

    const jumpToRefKey = (rawKey: string) => {
        const key = rawKey.trim();
        if (!key) return;
        const h = store.handles()[store.active()];
        overlay.setRefsOpen(false);
        if (!h) return;
        if (h.kind === "pdf") {
            const dests = h.dests();
            const bare = canonCiteKey(key);
            const cands = [`bib.${bare}`, `cite.${bare}`, bare, key];
            const dest = cands.find((d) => dests.has(d)) ?? `bib.${bare}`;
            h.goToDest(dest, "link");
            return;
        }
        if (h.kind === "dom") {
            if (!h.gotoAnchor(key)) h.gotoAnchor(`bib.${key}`);
            return;
        }
        const esc = key.replace(/(["\\])/g, "\\$1");
        const anchor = h.bodyEl?.querySelector<HTMLElement>(
            `[data-bib-key="${esc}"]`,
        );
        if (anchor) {
            nav.onNavBegin();
            const pre = capturePos(h);
            anchor.scrollIntoView({ block: "center" });
            anchor.classList.remove("cite-flash");
            void anchor.offsetWidth;
            anchor.classList.add("cite-flash");
            nav.onDestJump(store.active(), key, pre, capturePos(h));
            return;
        }
        h.mirrorDest(key);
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
        const seen = new Set<string>();
        for (const entry of store.bibIndex().entries()) {
            const id = store.citeMeta(entry.key)?.arxivId ?? entry.arxivId;
            if (!id) continue;
            seen.add(canonArxivKey(id) || id.toLowerCase());
        }
        return seen.size;
    };

    let pendingAuthTaskId: string | null = null;
    const openTranslateAuth = (taskId: string) => {
        pendingAuthTaskId = taskId;
        overlay.setRefsOpen(true);
    };
    const consumePendingAuthTaskId = () => {
        const id = pendingAuthTaskId;
        pendingAuthTaskId = null;
        return id;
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
        setLatexCard: (v) => {
            if (!v) {
                overlay.closeCardIf("latex");
                return;
            }
            const side = v.side ?? store.active();
            const h = store.handles()[side];
            const returnFocusEl =
                h?.kind === "pdf"
                    ? (h.session?.viewer.container ?? h.el)
                    : (h?.el ?? null);
            overlay.setCard({
                kind: "latex",
                via: "cmd",
                scrollEl: h?.el ?? refs.panesEl() ?? null,
                triggerEl: null,
                returnFocusEl,
                ...v,
                side,
            });
        },
        chunkOf: (key) => store.dualByKey().get(key),
        hasOpenCard: () => overlay.hasOpenCard(),
        isClickSuppressed: overlay.isClickSuppressed,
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
            citeIndex: store.bibIndex(),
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
        citeCard: () => openCiteCardForHit(hit),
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

    const barSuppressed = () => overlay.isSuppressed("floatbar");
    const cursorSuppressed = () => overlay.isSuppressed("cursor");
    let inspCtl: { disarm(): void; dispose(): void } | null = null;
    createEffect(() => {
        if (overlay.isSuppressed("inspect")) inspCtl?.disarm();
    });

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
            const rawSide = trigger.closest(".pane")?.getAttribute("data-side");
            const side =
                rawSide === "original" || rawSide === "translated"
                    ? rawSide
                    : undefined;
            overlay.setCard({
                kind: "arxiv",
                side,
                id,
                via: via ?? "tap",
                triggerEl: trigger,
                scrollEl: el,
                rect:
                    trigger.getClientRects()[0] ??
                    trigger.getBoundingClientRect(),
                onCardEnter: () => arxivHoverCtl?.cardEnter(),
                onCardLeave: () => arxivHoverCtl?.cardLeave(),
                onDismiss: () => arxivHoverCtl?.reset(),
            });
            arxivHoverCtl?.markOpened(trigger);
        };
        const ctl = attachHoverCard<string>({
            surfaceEl: el,
            hostEl: el,
            cardSel: ".reader-pop",
            focusableInCardSel: ".reader-pop button, .reader-pop a[href]",
            overlay,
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
                    openArxivCard(hit.payload, hit.key, "tap");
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
                canFind: () => store.mode() !== "guide",
                cardKind: () => overlay.activeCard()?.kind,
            },
            { stack: overlay.escStack },
        );

        const insp = attachInspect({
            rootEl: () => refs.panesEl(),
            handleOf: (side) => store.handles()[side],
            hasLiveSelection: () => hasLiveSelection(document),
            enabled: () => !overlay.isSuppressed("inspect"),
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
        inspCtl = insp;

        onCleanup(() => {
            detachMath();
            keys.dispose();
            insp.dispose();
            if (inspCtl === insp) inspCtl = null;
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
        jumpToCite,
        ct,
        openTranslateAuth,
        refsTotal: () => store.bibIndex().size,
        refsCount,
        translateEntry,
        refsPanelProps: () => ({
            entries: store.bibIndex().entries(),
            meta: store.citeMeta,
            keptKeys: store.keptKeys,
            onToggleKeep: store.toggleKeep,
            exportBibUrl: (opts?: { all?: boolean; keys?: string[] }) =>
                api.refsBibUrl(store.taskId(), { ...opts, download: true }),
            onOpen: store.ensureRefMeta,
            consumePendingAuthTaskId,
            ct,
            active: () => overlay.topModal() === "refs",
            onJumpRef: jumpToRefKey,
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
