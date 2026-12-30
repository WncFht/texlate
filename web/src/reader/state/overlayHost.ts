// state/overlayHost —— 阅读器唯一浮层宿主与 EscStack（Strict DAG 第 2 层：readerStore → overlayHost → navController → commandBus / alignController）。
// 严格三槽正交分离：
//   1. lightbox（强模态独立槽，独享 Tab 焦点环与 Ctrl+F 拦截）
//   2. activeCard（互斥气泡卡片槽：cite | usages | latex | arxiv | share | stats）
//   3. panels（面板槽：find / refs / sidebar / help）

import { createSignal } from "solid-js";
import type { BibEntry } from "../cite/citations";
import type { MathTex } from "../cite/copyLatex";
import type { UsageEntry, UsageSite } from "../cite/usages";
import type { RectLike } from "../cards/PopoverCard";
import type { LightboxPdfPage } from "../panes/FigureLightbox";
import type { FigBox } from "../pdf/pdfFigureDetect";
import type { Mode } from "../chrome/Toolbar";
import type { DocId } from "../logic/alignment";
import { EscStack } from "../cmd/keymap";

export interface LightboxOverlayState {
    side: DocId;
    pdfPage: LightboxPdfPage;
    box: FigBox;
    pageNum: number;
    figLabel: string;
    fallbackFocus?: () => HTMLElement | null;
}

export interface CiteOverlayCard {
    readonly kind: "cite";
    token?: number;
    side?: DocId;
    rect: RectLike;
    dest?: string;
    entry?: BibEntry;
    clone?: HTMLElement;
    loading?: boolean;
    notFound?: boolean;
    keepKey?: string;
    onJump(): void;
    onShowUsages?(): void;
    usagesCount?: number;
    onCardEnter?(): void;
    onCardLeave?(): void;
    onClose?(restoreFocus: boolean): void;
}

export interface UsagesOverlayCard {
    readonly kind: "usages";
    token?: number;
    side?: DocId;
    rect: RectLike;
    entry: UsageEntry;
    onJump(site: UsageSite): void;
    onJumpTarget(): void;
    onCardEnter?(): void;
    onCardLeave?(): void;
    onClose?(restoreFocus: boolean): void;
}

export interface LatexOverlayCard {
    readonly kind: "latex";
    token?: number;
    rect: RectLike;
    tex: MathTex | null;
    load?(): Promise<MathTex | null>;
    inline: boolean;
    onClose?(restoreFocus: boolean): void;
}

export interface ArxivOverlayCard {
    readonly kind: "arxiv";
    token?: number;
    rect: RectLike;
    id: string;
    onCardEnter?(): void;
    onCardLeave?(): void;
    onClose?(restoreFocus: boolean): void;
}

export type OverlayCard =
    | CiteOverlayCard
    | UsagesOverlayCard
    | LatexOverlayCard
    | ArxivOverlayCard
    | {
          readonly kind: "share";
          token?: number;
          onClose?(restoreFocus: boolean): void;
      }
    | {
          readonly kind: "stats";
          token?: number;
          onClose?(restoreFocus: boolean): void;
      };

export interface OverlayHostDeps {
    onOpenRefs?(): void;
    onCloseFind?(): void;
    shareBtnEl?(): HTMLButtonElement | undefined;
    statsBtnEl?(): HTMLButtonElement | undefined;
}

export function createOverlayHost(initialDeps: OverlayHostDeps = {}) {
    let deps: OverlayHostDeps = { ...initialDeps };
    const setHooks = (next: Partial<OverlayHostDeps>) => {
        deps = { ...deps, ...next };
    };

    // 1. 强模态独立槽
    const [lightbox, setLightbox] = createSignal<LightboxOverlayState | null>(
        null,
    );

    // 2. 互斥气泡卡片槽
    const [activeCard, setActiveCard] = createSignal<OverlayCard | null>(null);

    // 3. 面板槽
    const [findOpen, setFindOpen] = createSignal(false);
    const [refsOpen, setRawRefsOpen] = createSignal(false);
    const [sidebarOpen, setSidebarOpen] = createSignal(false);
    const [helpOpen, setHelpOpen] = createSignal(false);

    let refsDismiss: (() => void) | null = null;
    let sidebarTriggerEl: (() => HTMLElement | undefined) | null = null;
    let nextCardToken = 0;
    let lastDismissEvent: Event | null = null;

    const markDismissed = (ev?: Event) => {
        if (!ev) return;
        lastDismissEvent = ev;
        queueMicrotask(() => {
            if (lastDismissEvent === ev) lastDismissEvent = null;
        });
    };

    const setRefsOpen = (v: boolean | ((prev: boolean) => boolean)) => {
        const next = typeof v === "function" ? v(refsOpen()) : v;
        if (next) deps.onOpenRefs?.();
        setRawRefsOpen(next);
    };

    const closeCard = (restoreFocus = false) => {
        const cur = activeCard();
        if (!cur) return;
        setActiveCard(null);
        cur.onClose?.(restoreFocus);
    };

    const closeCardIf = (kind: OverlayCard["kind"], restoreFocus = false) => {
        const cur = activeCard();
        if (cur?.kind !== kind) return;
        setActiveCard(null);
        cur.onClose?.(restoreFocus);
    };

    const closeCardByToken = (token: number, restoreFocus = false) => {
        const cur = activeCard();
        if (!cur || cur.token !== token) return;
        setActiveCard(null);
        cur.onClose?.(restoreFocus);
    };

    const setCard = (next: OverlayCard | null): number => {
        const prev = activeCard();
        if (!next) {
            if (prev) {
                setActiveCard(null);
                prev.onClose?.(false);
            }
            return 0;
        }
        const token = ++nextCardToken;
        setActiveCard({ ...next, token });
        prev?.onClose?.(false);
        return token;
    };

    const closeCardForSide = (side: DocId) => {
        const cur = activeCard();
        if (cur && "side" in cur && cur.side === side) {
            setActiveCard(null);
            cur.onClose?.(false);
        }
    };

    const updateCiteCard = (
        token: number,
        patch: Partial<Pick<CiteOverlayCard, "entry" | "loading" | "notFound">>,
    ) => {
        setActiveCard((cur) =>
            cur?.kind === "cite" && cur.token === token
                ? { ...cur, ...patch }
                : cur,
        );
    };

    const updateUsagesCard = (
        token: number,
        patch: Partial<Pick<UsagesOverlayCard, "entry">>,
    ) => {
        setActiveCard((cur) =>
            cur?.kind === "usages" && cur.token === token
                ? { ...cur, ...patch }
                : cur,
        );
    };

    const toggleShare = () => {
        const cur = activeCard();
        if (cur?.kind === "share") {
            closeCard(false);
            return;
        }
        setCard({ kind: "share" });
    };

    const toggleStats = () => {
        const cur = activeCard();
        if (cur?.kind === "stats") {
            closeCard(false);
            return;
        }
        setCard({ kind: "stats" });
    };

    const closeLightbox = () => setLightbox(null);

    const closeLightboxForSide = (side: DocId) => {
        if (lightbox()?.side === side) setLightbox(null);
    };

    const resetAll = () => {
        setLightbox(null);
        closeCard(false);
        if (findOpen()) {
            if (deps.onCloseFind) deps.onCloseFind();
            else setFindOpen(false);
        }
        setRawRefsOpen(false);
        setSidebarOpen(false);
        setHelpOpen(false);
    };

    /** 切换视图模式时收起将被隐藏的浮层（无循环依赖：navController 单向调用 overlayHost）。 */
    const closeHiddenOverlays = (next: Mode) => {
        if (next === "guide") {
            setLightbox(null);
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
        if (lb && lb.side !== next) setLightbox(null);
        const cur = activeCard();
        if (cur && "side" in cur && cur.side && cur.side !== next) {
            closeCard(false);
        }
    };

    // 统一 EscStack：lightbox > card > find > refs > sidebar > help > sel > sent
    const escStack = new EscStack();
    escStack.bind("lightbox", {
        isOpen: () => lightbox() != null,
        close: closeLightbox,
    });
    escStack.bind("card", {
        isOpen: () => activeCard() != null,
        close: () => {
            const cur = activeCard();
            if (!cur) return;
            setActiveCard(null);
            if (cur.kind === "share") deps.shareBtnEl?.()?.focus();
            else if (cur.kind === "stats") deps.statsBtnEl?.()?.focus();
            else cur.onClose?.(true);
        },
    });
    escStack.bind("find", {
        isOpen: () => findOpen(),
        close: () => {
            if (deps.onCloseFind) deps.onCloseFind();
            else setFindOpen(false);
        },
    });
    escStack.bind("refs", {
        isOpen: () => refsOpen(),
        close: () => {
            if (refsDismiss) refsDismiss();
            else setRawRefsOpen(false);
        },
    });
    escStack.bind("sidebar", {
        isOpen: () => sidebarOpen(),
        close: () => {
            setSidebarOpen(false);
            sidebarTriggerEl?.()?.focus();
        },
    });
    escStack.bind("help", {
        isOpen: () => helpOpen(),
        close: () => setHelpOpen(false),
    });

    const EXTERNAL_OVERLAY_SEL =
        ".findbar, .tb-menu, .floatbar, dialog[open], .reader-pop";

    const shouldBlockSidebarDismiss = (target?: Node | null, ev?: Event) => {
        if (ev && ev === lastDismissEvent) return true;
        if (
            escStack.isOpen("lightbox") ||
            escStack.isOpen("refs") ||
            escStack.isOpen("help")
        ) {
            return true;
        }
        return (
            target instanceof Element &&
            target.closest(EXTERNAL_OVERLAY_SEL) != null
        );
    };

    const hasBlockingLayer = () =>
        escStack.isOpen("lightbox") ||
        escStack.isOpen("card") ||
        escStack.isOpen("find") ||
        escStack.isOpen("refs") ||
        escStack.isOpen("sidebar") ||
        escStack.isOpen("help");

    return {
        escStack,
        setHooks,
        markDismissed,
        // lightbox 槽
        lightbox,
        openLightbox: setLightbox,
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
        updateCiteCard,
        updateUsagesCard,
        shareOpen: () => activeCard()?.kind === "share",
        statsOpen: () => activeCard()?.kind === "stats",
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
        setSidebarTriggerEl: (fn: (() => HTMLElement | undefined) | null) => {
            sidebarTriggerEl = fn;
        },
        helpOpen,
        setHelpOpen,
        // 协作方法
        closeHiddenOverlays,
        resetAll,
        shouldBlockSidebarDismiss,
        hasBlockingLayer,
    };
}

export type OverlayHost = ReturnType<typeof createOverlayHost>;
