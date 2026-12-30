// menuNav —— ARIA menu 交互契约共享件：menuitem ↑↓/Home/End roving、
// Tab 顺走收菜单、外部 pointerdown 收、Escape 收+焦点回触发钮、触发钮
// ArrowDown 开菜单聚焦首项。全站下拉菜单共用——Toolbar ⬇ 下载 / ⋯ 溢出、
// TaskList 清理 ▾、TaskRow ↻ 重试（RetryMenu）；dismiss 半件也服务
// ReaderView 分享弹层等非 menu 浮层。

import { createEffect, onCleanup } from "solid-js";

const ITEMS = "[role='menuitem']:not(:disabled)";

/** menu 容器 onKeyDown：方向键/Home/End 在 menuitem 间循环聚焦；Tab 顺走收菜单 */
export function menuRoving(e: KeyboardEvent, onTab: () => void): void {
    const items = [
        ...(e.currentTarget as HTMLElement).querySelectorAll<HTMLElement>(
            ITEMS,
        ),
    ];
    if (!items.length) return;
    const idx = items.indexOf(document.activeElement as HTMLElement);
    let next: number;
    if (e.key === "ArrowDown") next = idx < 0 ? 0 : (idx + 1) % items.length;
    else if (e.key === "ArrowUp") next = idx <= 0 ? items.length - 1 : idx - 1;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = items.length - 1;
    else if (e.key === "Tab") {
        onTab();
        return;
    } else return;
    e.preventDefault();
    items[next]?.focus();
}

/**
 * 触发钮 onKeyDown：ArrowDown → open() 且菜单渲染后聚焦首项
 * （ARIA menu button 模式）；root 给菜单挂载容器。
 */
export function menuTriggerKey(
    e: KeyboardEvent,
    open: () => void,
    root: () => HTMLElement | undefined,
): void {
    if (e.key !== "ArrowDown") return;
    e.preventDefault();
    open();
    queueMicrotask(() => root()?.querySelector<HTMLElement>(ITEMS)?.focus());
}

/**
 * dismiss 监听（须在组件作用域调用）：菜单打开时外部 pointerdown 收；
 * 默认 Escape 收且焦点回触发钮（并 stopImmediatePropagation 避免与 EscStack 双塌）；
 * 若弹层已纳入统一 EscStack，传 handleEscape: false 仅保留外部点击关闭。
 * 监听只在 open() 期间挂——菜单从不打开的组件不再为 document 级 listener 付全生命周期成本。
 */
export function bindMenuDismiss(opts: {
    open(): boolean;
    close(ev?: Event): void;
    wrap(): HTMLElement | undefined;
    trigger(): HTMLElement | undefined;
    handleEscape?: boolean;
}): void {
    createEffect(() => {
        if (!opts.open()) return;
        const onDown = (e: PointerEvent) => {
            const w = opts.wrap();
            if (w && !w.contains(e.target as Node)) opts.close(e);
        };
        const handleEsc = opts.handleEscape !== false;
        const onKey = (e: KeyboardEvent) => {
            if (e.key === "Escape") {
                if (e.target instanceof HTMLSelectElement) return;
                e.stopImmediatePropagation();
                e.stopPropagation();
                opts.close();
                opts.trigger()?.focus();
            }
        };
        document.addEventListener("pointerdown", onDown);
        if (handleEsc) document.addEventListener("keydown", onKey, true);
        onCleanup(() => {
            document.removeEventListener("pointerdown", onDown);
            if (handleEsc) document.removeEventListener("keydown", onKey, true);
        });
    });
}
