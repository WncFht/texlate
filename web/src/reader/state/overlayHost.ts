// state/overlayHost —— 阅读器唯一浮层宿主与 EscStack（Strict DAG 第 2 层：readerStore → overlayHost → navController → commandBus / alignController）。
// 单一状态源驱动：
//   - 统一单 pointerdown 塌单层（card/share/stats 优先于 sidebar）+ 只读 isClickSuppressed()；
//   - 统一单 capture scroll 关闭（显式 scrollEl + graceMs）；
//   - 卡片原子替换（onDismiss 纯通知无重入）+ prevFocus 继承 + consumeRestoredFocus 防 :focus-visible 死循环；
//   - 抑制通道与 topModal 直接由 LAYER_SPEC 单源派生。

import { createSignal, getOwner, onCleanup } from "solid-js";
import type { MathTex } from "../cite/copyLatex";
import type { UsageEntry, UsageSite } from "../cite/usages";
import type { RectLike } from "../cards/PopoverCard";
import type { LightboxPdfPage } from "../panes/FigureLightbox";
import type { FigBox } from "../pdf/pdfFigureDetect";
import type { Mode } from "../chrome/Toolbar";
import type { DocId } from "../logic/alignment";
import {
    EscStack,
    LAYER_SPEC,
    type EscLayer,
    type OverlayChannel,
} from "../cmd/keymap";

export type { OverlayChannel };

export const HOVER_SCROLL_GRACE = 600;

export type CardVia = "hover" | "tap" | "focus" | "cmd";

export interface CardMeta {
    token?: number;
    side?: DocId;
    via?: CardVia;
    triggerEl?: Element | null;
    /** 仅用于 Esc 关闭时的兜底焦点恢复（不豁免外部 pointerdown 关闭） */
    returnFocusEl?: Element | null;
    /** 显式传入才响应容器及其后代滚动关闭；share/stats 省略即免疫窗格滚动 */
    scrollEl?: Element | null;
    /** 滚动宽限毫秒数（hover/focus 默认 600ms，其余 0） */
    graceMs?: number;
    /** 纯通知型卸载/替换回调（仅用于外部清定时器/本地 token，严禁重入调用 closeCard） */
    onDismiss?(): void;
}

export interface LightboxOverlayState {
    side: DocId;
    pdfPage: LightboxPdfPage;
    box: FigBox;
    pageNum: number;
    figLabel: string;
    fallbackFocus?: () => HTMLElement | null;
}

export interface CiteOverlayCard extends CardMeta {
    readonly kind: "cite";
    rect: RectLike;
    refKey: string;
    onJump(): void;
    onShowUsages?(): void;
    usagesCount?: () => number | undefined;
    onCardEnter?(): void;
    onCardLeave?(): void;
}

export interface UsagesOverlayCard extends CardMeta {
    readonly kind: "usages";
    rect: RectLike;
    entry: UsageEntry;
    loading?: boolean;
    onJump(site: UsageSite): void;
    onJumpTarget(): void;
    onCardEnter?(): void;
    onCardLeave?(): void;
}

export interface LatexOverlayCard extends CardMeta {
    readonly kind: "latex";
    rect: RectLike;
    tex: MathTex | null;
    load?(): Promise<MathTex | null>;
    inline: boolean;
}

export interface ArxivOverlayCard extends CardMeta {
    readonly kind: "arxiv";
    rect: RectLike;
    id: string;
    onCardEnter?(): void;
    onCardLeave?(): void;
}

export interface ShareOverlayCard extends CardMeta {
    readonly kind: "share";
}

export interface StatsOverlayCard extends CardMeta {
    readonly kind: "stats";
}

export type OverlayCard =
    | CiteOverlayCard
    | UsagesOverlayCard
    | LatexOverlayCard
    | ArxivOverlayCard
    | ShareOverlayCard
    | StatsOverlayCard;

type InternalOverlayCard = OverlayCard & {
    prevFocus: HTMLElement | null;
    graceUntil: number;
};

export interface OverlayHostDeps {
    onOpenRefs?(): void;
    onCloseFind?(): void;
    shareBtnEl?(): HTMLButtonElement | undefined;
    statsBtnEl?(): HTMLButtonElement | undefined;
    doc?: Document;
}

const MODAL_SURFACE_SEL =
    ".fig-lightbox, .kbd-help, .refs-panel, .refs-backdrop, dialog[open]";
const SIDEBAR_KEEP_SEL = ".findbar, .tb-menu, .floatbar, dialog[open]";
const CARD_SURFACE_SEL = ".reader-pop, .share-pop, .stats-pop";

export type TriggerMatcher = (target: Element, isTouch: boolean) => boolean;

export function createOverlayHost(initialDeps: OverlayHostDeps = {}) {
    let deps: OverlayHostDeps = { ...initialDeps };
    const doc = deps.doc ?? document;
    const win = doc.defaultView ?? window;

    const setHooks = (next: Partial<OverlayHostDeps>) => {
        deps = { ...deps, ...next };
    };

    // 1. 强模态独立槽
    const [lightbox, setRawLightbox] =
        createSignal<LightboxOverlayState | null>(null);

    // 2. 互斥气泡卡片槽
    const [activeCard, setActiveCard] =
        createSignal<InternalOverlayCard | null>(null);

    // 3. 面板槽
    const [findOpen, setFindOpen] = createSignal(false);
    const [refsOpen, setRawRefsOpen] = createSignal(false);
    const [sidebarOpen, setSidebarOpen] = createSignal(false);
    const [helpOpen, setRawHelpOpen] = createSignal(false);

    let refsDismiss: (() => void) | null = null;
    let sidebarEl: HTMLElement | undefined;
    let sidebarTriggerEl: (() => HTMLElement | undefined) | null = null;
    let shareEl: HTMLElement | undefined;
    let statsEl: HTMLElement | undefined;
    let nextCardToken = 0;

    let clickSuppressed = false;
    let clickClearTimer = 0;
    let restoredFocusEl: HTMLElement | null = null;
    const triggerMatchers = new Set<TriggerMatcher>();

    const clearClickTimer = () => {
        if (clickClearTimer) {
            win.clearTimeout(clickClearTimer);
            clickClearTimer = 0;
        }
    };

    const resetClickSuppressed = () => {
        clearClickTimer();
        clickSuppressed = false;
    };

    const scheduleClickClear = () => {
        clearClickTimer();
        clickClearTimer = win.setTimeout(() => {
            clickClearTimer = 0;
            clickSuppressed = false;
        }, 0);
    };

    const suppressClickOnce = () => {
        clearClickTimer();
        clickSuppressed = true;
    };

    const isClickSuppressed = () => clickSuppressed;

    const matchesTrigger = (target: Element, isTouch: boolean): boolean => {
        for (const fn of triggerMatchers) {
            if (fn(target, isTouch)) return true;
        }
        return false;
    };

    const registerTriggerMatch = (fn: TriggerMatcher): (() => void) => {
        triggerMatchers.add(fn);
        return () => triggerMatchers.delete(fn);
    };

    const consumeRestoredFocus = (el: Element | null): boolean => {
        if (!restoredFocusEl || !el || el !== restoredFocusEl) return false;
        restoredFocusEl = null;
        return true;
    };

    const closeCard = (restoreFocus = false) => {
        const cur = activeCard();
        if (!cur) return;
        const pf = cur.prevFocus;
        const trig =
            cur.kind === "share"
                ? deps.shareBtnEl?.()
                : cur.kind === "stats"
                  ? deps.statsBtnEl?.()
                  : cur.triggerEl;
        setActiveCard(null);
        cur.onDismiss?.();
        if (!restoreFocus) return;
        const ae = doc.activeElement;
        const insideOrBody =
            !ae ||
            ae === doc.body ||
            (ae instanceof Element && ae.closest(CARD_SURFACE_SEL) != null);
        if (!insideOrBody) return;
        const target =
            cur.kind === "share" || cur.kind === "stats"
                ? trig
                : pf && pf.isConnected && pf !== doc.body
                  ? pf
                  : (cur.returnFocusEl ?? cur.triggerEl);
        if (target instanceof HTMLElement && target.isConnected) {
            restoredFocusEl = target;
            target.focus({ preventScroll: true });
            queueMicrotask(() => {
                if (restoredFocusEl === target) restoredFocusEl = null;
            });
        }
    };

    const closeCardIf = (kind: OverlayCard["kind"], restoreFocus = false) => {
        if (activeCard()?.kind !== kind) return;
        closeCard(restoreFocus);
    };

    const closeCardByToken = (token: number, restoreFocus = false) => {
        const cur = activeCard();
        if (!cur || cur.token !== token) return;
        closeCard(restoreFocus);
    };

    const setCard = (next: OverlayCard | null): number => {
        const prev = activeCard();
        if (!next) {
            if (prev) closeCard(false);
            return 0;
        }
        const token = ++nextCardToken;
        const ae =
            doc.activeElement instanceof HTMLElement ? doc.activeElement : null;
        const prevFocus =
            prev && ae && ae.closest(CARD_SURFACE_SEL) != null
                ? prev.prevFocus
                : ae;
        const graceMs =
            next.graceMs ??
            (next.via === "hover" || next.via === "focus"
                ? HOVER_SCROLL_GRACE
                : 0);
        const graceUntil = graceMs > 0 ? performance.now() + graceMs : 0;
        setActiveCard({ ...next, token, prevFocus, graceUntil });
        prev?.onDismiss?.();
        return token;
    };

    const closeCardForSide = (side: DocId) => {
        const cur = activeCard();
        if (cur && cur.side === side) closeCard(false);
    };

    const updateUsagesCard = (
        token: number,
        patch: Partial<Pick<UsagesOverlayCard, "entry" | "loading">>,
    ) => {
        setActiveCard((cur) =>
            cur?.kind === "usages" && cur.token === token
                ? { ...cur, ...patch }
                : cur,
        );
    };

    const openLightbox = (next: LightboxOverlayState | null) => {
        if (next) closeCard(false);
        setRawLightbox(next);
    };

    const setRefsOpen = (v: boolean | ((prev: boolean) => boolean)) => {
        const next = typeof v === "function" ? v(refsOpen()) : v;
        if (next) {
            closeCard(false);
            deps.onOpenRefs?.();
        }
        setRawRefsOpen(next);
    };

    const setHelpOpen = (v: boolean | ((prev: boolean) => boolean)) => {
        const next = typeof v === "function" ? v(helpOpen()) : v;
        if (next) closeCard(false);
        setRawHelpOpen(next);
    };

    const toggleShare = () => {
        if (activeCard()?.kind === "share") {
            closeCard(false);
            return;
        }
        setCard({ kind: "share" });
    };

    const toggleStats = () => {
        if (activeCard()?.kind === "stats") {
            closeCard(false);
            return;
        }
        setCard({ kind: "stats" });
    };

    const closeLightbox = () => setRawLightbox(null);

    const closeLightboxForSide = (side: DocId) => {
        if (lightbox()?.side === side) setRawLightbox(null);
    };

    const resetAll = () => {
        setRawLightbox(null);
        closeCard(false);
        if (findOpen()) {
            if (deps.onCloseFind) deps.onCloseFind();
            else setFindOpen(false);
        }
        setRawRefsOpen(false);
        setSidebarOpen(false);
        setRawHelpOpen(false);
        resetClickSuppressed();
    };

    /** 切换视图模式时收起将被隐藏的浮层（无循环依赖：navController 单向调用 overlayHost）。 */
    const closeHiddenOverlays = (next: Mode) => {
        if (next === "guide") {
            setRawLightbox(null);
            const cur = activeCard();
            if (cur && cur.kind !== "share" && cur.kind !== "stats") {
                closeCard(false);
            }
            setSidebarOpen(false);
            if (findOpen()) {
                if (deps.onCloseFind) deps.onCloseFind();
                else setFindOpen(false);
            }
            return;
        }
        if (next === "split") return;
        const lb = lightbox();
        if (lb && lb.side !== next) setRawLightbox(null);
        const cur = activeCard();
        if (cur && cur.side && cur.side !== next) {
            closeCard(false);
        }
    };

    // 统一 EscStack：顺序由 LAYER_SPEC 单源定义
    const escStack = new EscStack();
    escStack.bind("lightbox", {
        isOpen: () => lightbox() != null,
        close: closeLightbox,
    });
    escStack.bind("help", {
        isOpen: () => helpOpen(),
        close: () => setRawHelpOpen(false),
    });
    escStack.bind("refs", {
        isOpen: () => refsOpen(),
        close: () => {
            if (refsDismiss) refsDismiss();
            else setRawRefsOpen(false);
        },
    });
    escStack.bind("card", {
        isOpen: () => activeCard() != null,
        close: () => closeCard(true),
    });
    escStack.bind("find", {
        isOpen: () => findOpen(),
        close: () => {
            if (deps.onCloseFind) deps.onCloseFind();
            else setFindOpen(false);
        },
    });
    escStack.bind("sidebar", {
        isOpen: () => sidebarOpen(),
        close: () => {
            setSidebarOpen(false);
            sidebarTriggerEl?.()?.focus();
        },
    });

    const isSuppressed = (channel: OverlayChannel): boolean =>
        LAYER_SPEC.some(
            (s) => s.suppresses.includes(channel) && escStack.isOpen(s.id),
        );

    const topModal = (): EscLayer | null =>
        LAYER_SPEC.find((s) => s.modal && escStack.isOpen(s.id))?.id ?? null;

    const hasBlockingLayer = () =>
        escStack.isOpen("lightbox") ||
        escStack.isOpen("help") ||
        escStack.isOpen("refs") ||
        escStack.isOpen("card") ||
        escStack.isOpen("find") ||
        escStack.isOpen("sidebar");

    const cardContains = (cur: InternalOverlayCard, target: Node): boolean => {
        if (cur.kind === "share") return !!shareEl?.contains(target);
        if (cur.kind === "stats") return !!statsEl?.contains(target);
        return (
            target instanceof Element && target.closest(".reader-pop") != null
        );
    };

    const cardTriggerContains = (
        cur: InternalOverlayCard,
        target: Node,
    ): boolean => {
        const trig =
            cur.kind === "share"
                ? deps.shareBtnEl?.()
                : cur.kind === "stats"
                  ? deps.statsBtnEl?.()
                  : cur.triggerEl;
        return !!trig?.contains(target);
    };

    // capture 阶段重置 clickSuppressed：与 bubble 阶段任何 dismiss（含 Toolbar bindMenuDismiss）严格顺序无关
    const onPointerDownCapture = () => {
        resetClickSuppressed();
    };

    const onPointerDownBubble = (e: Event) => {
        const target = e.target;
        if (!(target instanceof Node)) return;
        const cur = activeCard();
        if (!cur && !sidebarOpen()) return;
        if (target instanceof Element && target.closest(MODAL_SURFACE_SEL)) {
            return;
        }
        const isTouch =
            (e as PointerEvent).pointerType === "touch";
        if (cur) {
            if (cardContains(cur, target)) return;
            if (cardTriggerContains(cur, target)) return;
            if (target instanceof Element && matchesTrigger(target, isTouch)) {
                return;
            }
            closeCard(false);
            suppressClickOnce();
            return;
        }
        if (sidebarOpen()) {
            if (lightbox() || helpOpen() || refsOpen()) return;
            if (sidebarEl?.contains(target)) return;
            if (sidebarTriggerEl?.()?.contains(target)) return;
            if (target instanceof Element && target.closest(SIDEBAR_KEEP_SEL)) {
                return;
            }
            setSidebarOpen(false);
            suppressClickOnce();
        }
    };

    const onScrollCapture = (e: Event) => {
        const cur = activeCard();
        if (!cur || !cur.scrollEl) return;
        if (performance.now() < cur.graceUntil) return;
        const target = e.target;
        if (!(target instanceof Node)) return;
        if (cardContains(cur, target)) return;
        if (!cur.scrollEl.contains(target)) return;
        closeCard(false);
    };

    const onPointerCancel = () => {
        resetClickSuppressed();
    };

    const onWinBlur = () => {
        resetClickSuppressed();
    };

    const onWinClickBubble = () => {
        if (clickSuppressed) scheduleClickClear();
    };

    doc.addEventListener("pointerdown", onPointerDownCapture, true);
    doc.addEventListener("pointerdown", onPointerDownBubble);
    doc.addEventListener("scroll", onScrollCapture, {
        capture: true,
        passive: true,
    });
    doc.addEventListener("pointercancel", onPointerCancel);
    win.addEventListener("blur", onWinBlur);
    win.addEventListener("click", onWinClickBubble);

    const dispose = () => {
        clearClickTimer();
        doc.removeEventListener("pointerdown", onPointerDownCapture, true);
        doc.removeEventListener("pointerdown", onPointerDownBubble);
        doc.removeEventListener("scroll", onScrollCapture, { capture: true });
        doc.removeEventListener("pointercancel", onPointerCancel);
        win.removeEventListener("blur", onWinBlur);
        win.removeEventListener("click", onWinClickBubble);
    };
    if (getOwner()) onCleanup(dispose);

    return {
        escStack,
        setHooks,
        dispose,
        // 点击抑制与悬停触发协调
        isClickSuppressed,
        suppressClickOnce,
        matchesTrigger,
        consumeRestoredFocus,
        registerTriggerMatch,
        // 策略查询（LAYER_SPEC 单源派生）
        isSuppressed,
        topModal,
        hasBlockingLayer,
        // lightbox 槽
        lightbox,
        openLightbox,
        closeLightbox,
        closeLightboxForSide,
        // activeCard 槽
        activeCard,
        hasOpenCard: () => activeCard() != null,
        setCard,
        closeCard,
        closeCardIf,
        closeCardByToken,
        closeCardForSide,
        updateUsagesCard,
        shareOpen: () => activeCard()?.kind === "share",
        statsOpen: () => activeCard()?.kind === "stats",
        setShareEl: (el: HTMLElement | undefined) => {
            shareEl = el;
        },
        setStatsEl: (el: HTMLElement | undefined) => {
            statsEl = el;
        },
        toggleShare,
        toggleStats,
        // panels 槽
        findOpen,
        setFindOpen,
        refsOpen,
        setRefsOpen,
        setRefsDismiss: (fn: (() => void) | null) => {
            refsDismiss = fn;
        },
        sidebarOpen,
        setSidebarOpen,
        setSidebarEl: (el: HTMLElement | undefined) => {
            sidebarEl = el;
        },
        setSidebarTriggerEl: (fn: (() => HTMLElement | undefined) | null) => {
            sidebarTriggerEl = fn;
        },
        helpOpen,
        setHelpOpen,
        // 协作方法
        closeHiddenOverlays,
        resetAll,
    };
}

export type OverlayHost = ReturnType<typeof createOverlayHost>;
