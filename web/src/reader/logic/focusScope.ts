// focusScope —— 模态浮层共享焦点域：挂载记录 prevFocus、微任务首焦、捕获期 Tab 环绕、卸载恢复。
// 仅在 active() 为真且不存在原生 <dialog open> 时接管 Tab，避免多层模态互抢。

import { onCleanup, onMount } from "solid-js";

const FOCUSABLE_SEL = [
    "a[href]",
    "button:not(:disabled)",
    "input:not(:disabled)",
    "select:not(:disabled)",
    "textarea:not(:disabled)",
    '[tabindex]:not([tabindex="-1"])',
].join(",");

export interface FocusScopeOpts {
    root: () => HTMLElement | undefined;
    active: () => boolean;
    initialFocus?: () => HTMLElement | undefined;
    fallbackFocus?: () => HTMLElement | null;
    doc?: Document;
}

const isVisibleFocusable = (el: HTMLElement): boolean =>
    el.getClientRects().length > 0;

export function useFocusScope(opts: FocusScopeOpts): void {
    const doc = opts.doc ?? document;

    onMount(() => {
        const prevFocus =
            doc.activeElement instanceof HTMLElement ? doc.activeElement : null;
        let cancelled = false;

        queueMicrotask(() => {
            if (cancelled || !opts.active()) return;
            if (doc.querySelector("dialog[open]")) return;
            const target = opts.initialFocus?.() ?? opts.root();
            target?.focus({ preventScroll: true });
        });

        const onKeyDown = (e: KeyboardEvent) => {
            if (e.key !== "Tab") return;
            if (!opts.active() || doc.querySelector("dialog[open]")) return;
            const root = opts.root();
            if (!root) return;
            const focusables = [
                ...root.querySelectorAll<HTMLElement>(FOCUSABLE_SEL),
            ].filter(isVisibleFocusable);
            if (!focusables.length) {
                e.preventDefault();
                root.focus({ preventScroll: true });
                return;
            }
            const first = focusables[0]!;
            const last = focusables[focusables.length - 1]!;
            const active = doc.activeElement;
            if (e.shiftKey) {
                if (
                    active === first ||
                    active === root ||
                    !root.contains(active)
                ) {
                    e.preventDefault();
                    last.focus({ preventScroll: true });
                }
            } else if (
                active === last ||
                active === root ||
                !root.contains(active)
            ) {
                e.preventDefault();
                first.focus({ preventScroll: true });
            }
        };

        doc.addEventListener("keydown", onKeyDown, true);
        onCleanup(() => {
            cancelled = true;
            doc.removeEventListener("keydown", onKeyDown, true);
            if (doc.querySelector("dialog[open]")) return;
            const ae = doc.activeElement;
            const root = opts.root();
            if (ae && ae !== doc.body && root && !root.contains(ae)) return;
            if (prevFocus && prevFocus.isConnected && prevFocus !== doc.body) {
                prevFocus.focus({ preventScroll: true });
            } else {
                opts.fallbackFocus?.()?.focus({ preventScroll: true });
            }
        });
    });
}
