// popover —— 统一悬浮卡定位组件 <PopoverCard> + 统一悬停/触屏/键盘控制器 attachHoverCard。
//
// 设计原则：
//   - 所有悬浮卡（CiteCard / UsagesCard / LatexCard）共享一套视口钳位/上翻定位，
//     绝不自带零散 document keydown Escape 监听——Esc 统一由单一 EscStack 塌层！
//   - 所有悬停卡宿主（PdfCards / DomPane / Usages）共享一套 dwell 150ms / 宽限关 350ms /
//     滚动宽限 600ms / 触屏 tap / :focus-visible / Tab 送焦 / 定时器全清控制器。

import { createEffect, onCleanup, type JSX } from "solid-js";
import { Portal } from "solid-js/web";

export type RectLike = Pick<DOMRect, "left" | "right" | "top" | "bottom">;

export interface CardPlacement {
    left: number;
    top: number;
    flipped: boolean;
    width: number;
}

export const CARD_GAP = 6;

/** 锚 rect → 卡几何：锚下方优先，不足且上方更宽则翻上；左右夹视口。 */
export function cardPlacement(
    rect: RectLike,
    cardH: number,
    vw: number,
    vh: number,
    cardW = 380,
    gap = CARD_GAP,
): CardPlacement {
    const width = Math.min(cardW, vw - 16);
    const left = Math.min(Math.max(8, rect.left), vw - width - 8);
    const below = vh - rect.bottom;
    let top = rect.bottom + gap;
    let flipped = false;
    if (
        below < cardH + gap + 8 &&
        rect.top > below &&
        rect.top - cardH - gap >= 8
    ) {
        top = rect.top - cardH - gap;
        flipped = true;
    } else {
        top = Math.min(top, vh - cardH - 8);
    }
    return { left, top: Math.max(8, top), flipped, width };
}

/** 夹取矩形进当前视口（长 figure/超屏锚防 0 可见像素） */
export function clampRectToViewport(r: RectLike): RectLike {
    const vh = window.innerHeight;
    const top = Math.min(Math.max(r.top, 0), vh);
    return {
        left: r.left,
        right: r.right,
        top,
        bottom: Math.min(Math.max(r.bottom, top), vh),
    };
}

export interface PopoverCardProps {
    rect: RectLike;
    class: string;
    ariaLabel: string;
    width?: number;
    /** 若提供，则在卡外 pointerdown 与外部滚动时自动关闭（用于右键/命令触发的弹层卡） */
    onClose?(): void;
    onCardEnter?(): void;
    onCardLeave?(): void;
    ref?(el: HTMLDivElement): void;
    children: JSX.Element;
}

export function PopoverCard(props: PopoverCardProps) {
    let el!: HTMLDivElement;

    const cardW = () => props.width ?? 380;
    const init = () =>
        cardPlacement(
            props.rect,
            240,
            window.innerWidth,
            window.innerHeight,
            cardW(),
            CARD_GAP,
        );

    createEffect(() => {
        const rect = props.rect;
        // 显式追踪 props.width（cardW），宽度变更时重跑 effect 刷新位置
        void cardW();
        let cancelled = false;
        const reposition = () => {
            if (cancelled || !el) return;
            const p = cardPlacement(
                rect,
                el.offsetHeight,
                window.innerWidth,
                window.innerHeight,
                cardW(),
                CARD_GAP,
            );
            el.style.top = `${p.top}px`;
            el.style.left = `${p.left}px`;
            el.dataset.placement = p.flipped ? "top" : "bottom";
        };
        // 异步内容（如远端引用元信息）撑高弹层时重新钳位，避免裁出视口下沿；
        // <Portal> 内 ref 在其内部 effect 赋值，须放进微任务确保 el 已就绪再挂载观察者
        let ro: ResizeObserver | undefined;
        const observe = () => {
            if (cancelled || !el || ro || typeof ResizeObserver !== "function")
                return;
            ro = new ResizeObserver(reposition);
            ro.observe(el);
        };
        queueMicrotask(() => {
            reposition();
            observe();
        });
        onCleanup(() => {
            cancelled = true;
            ro?.disconnect();
        });
    });

    createEffect(() => {
        const close = props.onClose;
        if (!close) return;
        const onDown = (e: Event) => {
            if (el && !el.contains(e.target as Node)) close();
        };
        const onScroll = (e: Event) => {
            if (el && e.target instanceof Node && el.contains(e.target)) return;
            close();
        };
        document.addEventListener("pointerdown", onDown);
        document.addEventListener("scroll", onScroll, {
            capture: true,
            passive: true,
        });
        onCleanup(() => {
            document.removeEventListener("pointerdown", onDown);
            document.removeEventListener("scroll", onScroll, { capture: true });
        });
    });

    // 通过 Portal 挂载到 body，逃离 .pane-body 的 isolation: isolate 层叠上下文
    return (
        <Portal>
            <div
                ref={(n) => {
                    el = n;
                    props.ref?.(n);
                }}
                class={`reader-pop ${props.class}`}
                role="dialog"
                aria-label={props.ariaLabel}
                style={{
                    left: `${init().left}px`,
                    top: `${init().top}px`,
                    width: `${init().width}px`,
                }}
                onPointerEnter={() => props.onCardEnter?.()}
                onPointerLeave={() => props.onCardLeave?.()}
            >
                {props.children}
            </div>
        </Portal>
    );
}

// ------------------------------------------------------------ 统一悬停卡控制器

export const HOVER_OPEN_DELAY = 150;
export const HOVER_CLOSE_DELAY = 350;
export const HOVER_SCROLL_GRACE = 600;

export interface HoverCardSpec<T> {
    /** pointer/click/contextmenu 挂点容器（bodyEl / viewer.container） */
    surfaceEl: HTMLElement;
    /** focusin/focusout/keydown/scroll 挂点容器（paneEl / scrollEl） */
    hostEl: HTMLElement;
    /** 滚动事件容器（缺省同 hostEl） */
    scrollEl?: HTMLElement;
    /** 卡片元素 CSS 选择器（pointerout/focusout 判定是否进卡） */
    cardSel: string;
    /** 卡内首个可聚焦元素选择器（Tab 直送卡内首项） */
    focusableInCardSel: string;
    /** 判断当前卡片是否已打开 */
    isOpen(): boolean;
    /** 从事件目标解析悬停/聚焦/点击目标；via 区分事件类型 */
    resolve(
        target: EventTarget | null,
        via: "hover" | "tap" | "click" | "focus" | "contextmenu",
        isTouch: boolean,
    ): { key: Element; payload: T } | null;
    /** 打开卡片 */
    onOpen(
        payload: T,
        trigger: Element,
        via: "hover" | "tap" | "focus" | "contextmenu",
    ): void;
    /** 关闭卡片 */
    onClose(): void;
    /** 点击非卡/非命中目标或需要点击穿透时的自定义处理（返回 true 表示已消费） */
    onClick?(
        e: MouseEvent,
        isTouch: boolean,
        resolved: { key: Element; payload: T } | null,
    ): boolean;
    /** 是否捕获期监听 click（PdfPane 需 capture 抢在 pdf.js onclick 之前） */
    captureClick?: boolean;
    /** 是否处理 contextmenu（命中时 preventDefault+stopPropagation 并直开卡） */
    handleContextMenu?: boolean;
    /** 自定义 contextmenu 开卡回调（缺省走 onOpen） */
    onContextMenuOpen?(e: MouseEvent, payload: T, trigger: Element): void;
}

export interface HoverCardCtl {
    cardEnter(): void;
    cardLeave(): void;
    /** 手动记账当前激活触发元素 + 设滚动宽限（命令/外部开卡用） */
    markOpened(trigger: Element | null, host?: Element | null): void;
    close(refocus?: boolean): void;
    clearTimers(): void;
    curTrigger(): Element | null;
    dispose(): void;
}

export function attachHoverCard<T>(spec: HoverCardSpec<T>): HoverCardCtl {
    let openTimer = 0;
    let closeTimer = 0;
    let curHost: Element | null = null;
    let curTrigger: Element | null = null;
    let lastTouch = false;
    let scrollGraceUntil = 0;
    let suppressFocusOpenFor: Element | null = null;

    const scrollTarget = spec.scrollEl ?? spec.hostEl;

    const clearTimers = () => {
        window.clearTimeout(openTimer);
        window.clearTimeout(closeTimer);
        openTimer = closeTimer = 0;
    };

    const doClose = (refocus = false) => {
        clearTimers();
        const trig = curTrigger;
        curHost = null;
        curTrigger = null;
        const wasOpen = spec.isOpen();
        spec.onClose();
        if (
            wasOpen &&
            refocus &&
            trig instanceof HTMLElement &&
            trig.isConnected &&
            trig !== document.activeElement
        ) {
            suppressFocusOpenFor = trig;
            trig.focus({ preventScroll: true });
        }
    };

    const scheduleOpen = (fn: () => void) => {
        window.clearTimeout(openTimer);
        openTimer = window.setTimeout(() => {
            openTimer = 0;
            fn();
        }, HOVER_OPEN_DELAY);
    };

    const scheduleClose = () => {
        window.clearTimeout(closeTimer);
        closeTimer = window.setTimeout(() => doClose(false), HOVER_CLOSE_DELAY);
    };

    const markOpened = (
        trigger: Element | null,
        host: Element | null = trigger,
    ) => {
        window.clearTimeout(closeTimer);
        closeTimer = 0;
        curTrigger = trigger;
        curHost = host;
        scrollGraceUntil = performance.now() + HOVER_SCROLL_GRACE;
    };

    const onPointerDown = (e: PointerEvent) => {
        lastTouch = e.pointerType === "touch";
    };

    const onOver = (e: PointerEvent) => {
        if (e.pointerType === "touch") return;
        const hit = spec.resolve(e.target, "hover", false);
        if (!hit) return;
        if (hit.key === curHost) {
            window.clearTimeout(closeTimer);
            closeTimer = 0;
            if (!spec.isOpen() && !openTimer) {
                scheduleOpen(() => {
                    if (!hit.key.isConnected) return;
                    markOpened(hit.key);
                    spec.onOpen(hit.payload, hit.key, "hover");
                });
            }
            return;
        }
        clearTimers();
        curHost = hit.key;
        scheduleOpen(() => {
            if (!hit.key.isConnected) return;
            markOpened(hit.key);
            spec.onOpen(hit.payload, hit.key, "hover");
        });
    };

    const onOut = (e: PointerEvent) => {
        const rel = e.relatedTarget as Element | null;
        if (rel?.closest?.(spec.cardSel)) return;
        const from = spec.resolve(e.target, "hover", false)?.key ?? null;
        const to = rel
            ? (spec.resolve(rel, "hover", false)?.key ?? null)
            : null;
        if (from && from === to) return;
        if (rel && rel === curHost) return;
        if (from) {
            window.clearTimeout(openTimer);
            openTimer = 0;
            scheduleClose();
            return;
        }
        if (spec.isOpen() && performance.now() >= scrollGraceUntil) {
            scheduleClose();
        }
    };

    const onClick = (e: MouseEvent) => {
        const tgt = e.target as Element | null;
        if (tgt?.closest?.(spec.cardSel)) return;
        const hit = spec.resolve(tgt, lastTouch ? "tap" : "click", lastTouch);
        if (spec.onClick) {
            if (spec.onClick(e, lastTouch, hit)) return;
        }
        if (!hit) {
            if (spec.isOpen()) doClose(false);
            return;
        }
        clearTimers();
        markOpened(hit.key);
        spec.onOpen(hit.payload, hit.key, "tap");
    };

    const onContextMenu = (e: MouseEvent) => {
        if (!spec.handleContextMenu || e.shiftKey) return;
        const hit = spec.resolve(e.target, "contextmenu", false);
        if (!hit) return;
        e.preventDefault();
        e.stopPropagation();
        clearTimers();
        markOpened(hit.key);
        if (spec.onContextMenuOpen) {
            spec.onContextMenuOpen(e, hit.payload, hit.key);
        } else {
            spec.onOpen(hit.payload, hit.key, "contextmenu");
        }
    };

    const onFocusIn = (e: FocusEvent) => {
        const t = e.target as HTMLElement | null;
        if (suppressFocusOpenFor) {
            const s = suppressFocusOpenFor;
            suppressFocusOpenFor = null;
            if (t === s) return;
        }
        if (!(t instanceof HTMLElement) || !t.matches(":focus-visible")) return;
        const hit = spec.resolve(t, "focus", false);
        if (!hit) return;
        clearTimers();
        markOpened(hit.key);
        spec.onOpen(hit.payload, hit.key, "focus");
    };

    const onFocusOut = (e: FocusEvent) => {
        const rel = e.relatedTarget as Element | null;
        if (rel?.closest?.(spec.cardSel)) return;
        const hit = spec.resolve(e.target, "focus", false);
        if (!hit && !spec.isOpen()) return;
        if (performance.now() < scrollGraceUntil) return;
        scheduleClose();
    };

    const onKeyDown = (e: KeyboardEvent) => {
        if (e.key !== "Tab" || e.shiftKey) return;
        if (!spec.isOpen() || document.activeElement !== curTrigger) return;
        const el =
            spec.hostEl.querySelector<HTMLElement>(spec.focusableInCardSel) ??
            document.querySelector<HTMLElement>(spec.focusableInCardSel);
        if (!el) return;
        e.preventDefault();
        el.focus();
    };

    const onScroll = () => {
        if (spec.isOpen() && performance.now() >= scrollGraceUntil) {
            doClose(false);
        }
    };

    const clickCap = !!spec.captureClick;
    spec.surfaceEl.addEventListener("pointerdown", onPointerDown, true);
    spec.surfaceEl.addEventListener("pointerover", onOver);
    spec.surfaceEl.addEventListener("pointerout", onOut);
    spec.surfaceEl.addEventListener("click", onClick, clickCap);
    if (spec.handleContextMenu)
        spec.surfaceEl.addEventListener("contextmenu", onContextMenu);
    spec.hostEl.addEventListener("focusin", onFocusIn);
    spec.hostEl.addEventListener("focusout", onFocusOut);
    spec.hostEl.addEventListener("keydown", onKeyDown);
    scrollTarget.addEventListener("scroll", onScroll, {
        passive: true,
        capture: true,
    });

    return {
        cardEnter() {
            window.clearTimeout(closeTimer);
            closeTimer = 0;
        },
        cardLeave() {
            scheduleClose();
        },
        markOpened,
        close: doClose,
        clearTimers,
        curTrigger: () => curTrigger,
        dispose() {
            clearTimers();
            spec.surfaceEl.removeEventListener(
                "pointerdown",
                onPointerDown,
                true,
            );
            spec.surfaceEl.removeEventListener("pointerover", onOver);
            spec.surfaceEl.removeEventListener("pointerout", onOut);
            spec.surfaceEl.removeEventListener("click", onClick, clickCap);
            if (spec.handleContextMenu)
                spec.surfaceEl.removeEventListener(
                    "contextmenu",
                    onContextMenu,
                );
            spec.hostEl.removeEventListener("focusin", onFocusIn);
            spec.hostEl.removeEventListener("focusout", onFocusOut);
            spec.hostEl.removeEventListener("keydown", onKeyDown);
            scrollTarget.removeEventListener("scroll", onScroll, true);
        },
    };
}
