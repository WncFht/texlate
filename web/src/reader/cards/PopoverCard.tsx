// popover —— 统一悬浮卡定位组件 <PopoverCard> + 统一悬停/触屏/键盘控制器 attachHoverCard。
//
// 设计原则：
//   - 外部 pointerdown / capture scroll / Esc 塌层 / 焦点恢复全部归 overlayHost 单源托管，
//     PopoverCard 与 attachHoverCard 不再自带全局关闭监听或反向重入回调。
//   - 方向锁定仅在首次测得真实 offsetHeight > 0 后生效，随 token / rect 变化与 window.resize 解锁。

import { createEffect, onCleanup, type JSX } from "solid-js";
import { Portal } from "solid-js/web";
import type { OverlayHost } from "../state/overlayHost";

export type RectLike = Pick<DOMRect, "left" | "right" | "top" | "bottom">;

export interface CardPlacement {
    left: number;
    top: number;
    flipped: boolean;
    width: number;
}

export const CARD_GAP = 6;

/** 锚 rect → 卡几何：锚下方优先，不足且上方更宽则翻上；锁定方向后仅钳位不再跳翻。 */
export function cardPlacement(
    rect: RectLike,
    cardH: number,
    vw: number,
    vh: number,
    cardW = 380,
    gap = CARD_GAP,
    lockedFlip: boolean | null = null,
): CardPlacement {
    const width = Math.min(cardW, vw - 16);
    const left = Math.min(Math.max(8, rect.left), vw - width - 8);
    const below = vh - rect.bottom;
    const flipped =
        lockedFlip !== null
            ? lockedFlip
            : below < cardH + gap + 8 &&
              rect.top > below &&
              rect.top - cardH - gap >= 8;
    const maxTop = Math.max(8, vh - cardH - 8);
    const rawTop = flipped ? rect.top - cardH - gap : rect.bottom + gap;
    return {
        left,
        top: Math.max(8, Math.min(rawTop, maxTop)),
        flipped,
        width,
    };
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
    /** 卡片实例代次号：切卡时重置方向锁（兼容非 keyed <Match>） */
    token?: number;
    class: string;
    ariaLabel: string;
    width?: number;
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
        // 显式追踪 token 与 width，切卡或改宽时清空方向锁重新定位
        void props.token;
        void cardW();
        let lockedFlip: boolean | null = null;
        let cancelled = false;
        const reposition = () => {
            if (cancelled || !el) return;
            const h = el.offsetHeight;
            const p = cardPlacement(
                rect,
                h,
                window.innerWidth,
                window.innerHeight,
                cardW(),
                CARD_GAP,
                lockedFlip,
            );
            if (h > 0 && lockedFlip === null) lockedFlip = p.flipped;
            el.style.top = `${p.top}px`;
            el.style.left = `${p.left}px`;
            el.style.width = `${p.width}px`;
            el.dataset.placement = p.flipped ? "top" : "bottom";
        };
        const onResize = () => {
            lockedFlip = null;
            reposition();
        };
        // 异步内容（如远端引用元信息）撑高弹层时重新钳位，避免裁出视口下沿且不跳翻；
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
        window.addEventListener("resize", onResize);
        onCleanup(() => {
            cancelled = true;
            ro?.disconnect();
            window.removeEventListener("resize", onResize);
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

export interface HoverCardSpec<T> {
    /** pointer/click 挂点容器（bodyEl / viewer.container） */
    surfaceEl: HTMLElement;
    /** focusin/focusout/keydown 挂点容器（paneEl / scrollEl） */
    hostEl: HTMLElement;
    /** 卡片元素 CSS 选择器（pointerout/focusout 判定是否进卡） */
    cardSel: string;
    /** 卡内首个可聚焦元素选择器（Tab 直送卡内首项） */
    focusableInCardSel: string;
    /** 可选：接入唯一浮层宿主以注册触发器豁免与消费 Esc 恢复焦点防重开 */
    overlay?: OverlayHost;
    /** 判断当前卡片是否已打开 */
    isOpen(): boolean;
    /** 从事件目标解析悬停/聚焦/点击目标；via 区分事件类型 */
    resolve(
        target: EventTarget | null,
        via: "hover" | "tap" | "click" | "focus",
        isTouch: boolean,
    ): { key: Element; payload: T } | null;
    /** 打开卡片 */
    onOpen(payload: T, trigger: Element, via: "hover" | "tap" | "focus"): void;
    /** 本控制器因悬停移出/失焦/点空白主动发起关闭（绝不被 overlay.closeCard 反向调用） */
    onClose(): void;
    /** 点击非卡/非命中目标或需要点击穿透时的自定义处理（返回 true 表示已消费） */
    onClick?(
        e: MouseEvent,
        isTouch: boolean,
        resolved: { key: Element; payload: T } | null,
    ): boolean;
    /** 是否捕获期监听 click（PdfPane 需 capture 抢在 pdf.js onclick 之前） */
    captureClick?: boolean;
}

export interface HoverCardCtl {
    cardEnter(): void;
    cardLeave(): void;
    /** 手动记账当前激活触发元素（命令/外部开卡用） */
    markOpened(trigger: Element | null, host?: Element | null): void;
    /** 幂等清理定时器与触发器引用（供 overlayHost onDismiss 调用，绝不重入） */
    reset(): void;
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

    const clearTimers = () => {
        window.clearTimeout(openTimer);
        window.clearTimeout(closeTimer);
        openTimer = closeTimer = 0;
    };

    const reset = () => {
        clearTimers();
        curHost = null;
        curTrigger = null;
    };

    const doClose = () => {
        reset();
        spec.onClose();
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
        closeTimer = window.setTimeout(doClose, HOVER_CLOSE_DELAY);
    };

    const markOpened = (
        trigger: Element | null,
        host: Element | null = trigger,
    ) => {
        window.clearTimeout(closeTimer);
        closeTimer = 0;
        curTrigger = trigger;
        curHost = host;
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
                    spec.onOpen(hit.payload, hit.key, "hover");
                });
            }
            return;
        }
        clearTimers();
        curHost = hit.key;
        scheduleOpen(() => {
            if (!hit.key.isConnected) return;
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
            if (spec.isOpen()) doClose();
            return;
        }
        clearTimers();
        spec.onOpen(hit.payload, hit.key, "tap");
    };

    const onFocusIn = (e: FocusEvent) => {
        const t = e.target as HTMLElement | null;
        if (spec.overlay?.consumeRestoredFocus(t)) return;
        if (!(t instanceof HTMLElement) || !t.matches(":focus-visible")) return;
        const hit = spec.resolve(t, "focus", false);
        if (!hit) return;
        clearTimers();
        spec.onOpen(hit.payload, hit.key, "focus");
    };

    const onFocusOut = (e: FocusEvent) => {
        const rel = e.relatedTarget as Element | null;
        if (rel?.closest?.(spec.cardSel)) return;
        const hit = spec.resolve(e.target, "focus", false);
        if (!hit) return;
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

    const unregTrigger = spec.overlay?.registerTriggerMatch(
        (target, isTouch) =>
            spec.surfaceEl.contains(target) &&
            spec.resolve(target, isTouch ? "tap" : "click", isTouch) != null,
    );

    const clickCap = !!spec.captureClick;
    spec.surfaceEl.addEventListener("pointerdown", onPointerDown, true);
    spec.surfaceEl.addEventListener("pointerover", onOver);
    spec.surfaceEl.addEventListener("pointerout", onOut);
    spec.surfaceEl.addEventListener("click", onClick, clickCap);
    spec.hostEl.addEventListener("focusin", onFocusIn);
    spec.hostEl.addEventListener("focusout", onFocusOut);
    spec.hostEl.addEventListener("keydown", onKeyDown);

    return {
        cardEnter() {
            window.clearTimeout(closeTimer);
            closeTimer = 0;
        },
        cardLeave() {
            scheduleClose();
        },
        markOpened,
        reset,
        clearTimers,
        curTrigger: () => curTrigger,
        dispose() {
            reset();
            unregTrigger?.();
            spec.surfaceEl.removeEventListener(
                "pointerdown",
                onPointerDown,
                true,
            );
            spec.surfaceEl.removeEventListener("pointerover", onOver);
            spec.surfaceEl.removeEventListener("pointerout", onOut);
            spec.surfaceEl.removeEventListener("click", onClick, clickCap);
            spec.hostEl.removeEventListener("focusin", onFocusIn);
            spec.hostEl.removeEventListener("focusout", onFocusOut);
            spec.hostEl.removeEventListener("keydown", onKeyDown);
        },
    };
}
