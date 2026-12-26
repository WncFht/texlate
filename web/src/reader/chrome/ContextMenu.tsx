// ContextMenu —— 自定义右键菜单（Portal→body fixed + 递归子菜单 + cmdreg 桥）。
// 在 ReaderShell 中传入 handleEsc: false，由全局 EscStack 统一收单，避免零散 Escape 监听。

import { createSignal, For, onCleanup, onMount, Show } from "solid-js";
import { Portal } from "solid-js/web";
import { tPath } from "../../i18n";
import {
    SECTION_ORDER,
    type CmdCtx,
    type Command,
    type Registry,
} from "../cmd/commands";
import type { HitCtx } from "../cmd/hitContext";

export const MENU_MARGIN = 4;
const EST_W = 220;
const ITEM_H = 28;
export const SUB_OPEN_DELAY = 150;
export const SUB_CLOSE_DELAY = 300;

export interface CtxOpen {
    x: number;
    y: number;
    selection: string;
    target: EventTarget | null;
    hit?: HitCtx;
    cmd?: CmdCtx;
}

export interface CtxItem {
    id: string;
    label?: string;
    hint?: string;
    disabled?: boolean;
    checked?: boolean;
    danger?: boolean;
    sep?: boolean;
    children?: CtxItem[];
    action?(o: CtxOpen): void;
}

export interface Placed {
    left: number;
    top: number;
    flipX: boolean;
    flipY: boolean;
}

const estH = (items: CtxItem[]) => items.length * ITEM_H + 10;
const vw = () => window.innerWidth;
const vh = () => window.innerHeight;

export function placeMenu(
    x: number,
    y: number,
    w: number,
    h: number,
    vw_: number,
    vh_: number,
    m = MENU_MARGIN,
): Placed {
    let left = x;
    let top = y;
    let flipX = false;
    let flipY = false;
    if (x + w + m > vw_) {
        left = x - w;
        flipX = true;
    }
    if (y + h + m > vh_) {
        top = y - h;
        flipY = true;
    }
    left = Math.min(Math.max(m, left), Math.max(m, vw_ - w - m));
    top = Math.min(Math.max(m, top), Math.max(m, vh_ - h - m));
    return { left, top, flipX, flipY };
}

export interface AnchorRect {
    left: number;
    top: number;
    right: number;
    bottom: number;
}

export function placeSubmenu(
    a: AnchorRect,
    w: number,
    h: number,
    vw_: number,
    vh_: number,
    m = MENU_MARGIN,
): Placed {
    let left = a.right - 2;
    let top = a.top - 4;
    let flipX = false;
    if (left + w + m > vw_) {
        left = a.left - w + 2;
        flipX = true;
    }
    if (top + h + m > vh_) top = vh_ - h - m;
    left = Math.min(Math.max(m, left), Math.max(m, vw_ - w - m));
    top = Math.max(m, top);
    return { left, top, flipX, flipY: false };
}

const ENABLED = ":scope > li[role='menuitem']:not([aria-disabled='true'])";

interface LevelProps {
    items: CtxItem[];
    open: CtxOpen;
    onClose(): void;
    place(w: number, h: number): Placed;
    sub?: boolean;
    onArrowLeft?(): void;
    onSubEnter?(): void;
    autofocus?: boolean;
    handleEsc?: boolean;
}

function MenuLevel(props: LevelProps) {
    let ul!: HTMLUListElement;
    // eslint-disable-next-line solid/reactivity -- 开单快照坐标，不随 props 重排
    const [pos, setPos] = createSignal(props.place(EST_W, estH(props.items)));
    const [subIdx, setSubIdx] = createSignal(-1);
    const [anchor, setAnchor] = createSignal<AnchorRect | null>(null);
    let subLi: HTMLElement | undefined;
    let openT = 0;
    let closeT = 0;
    const clearT = () => {
        clearTimeout(openT);
        clearTimeout(closeT);
    };
    onCleanup(clearT);

    onMount(() => {
        setPos(props.place(ul.offsetWidth, ul.offsetHeight));
        if (props.autofocus)
            queueMicrotask(() =>
                ul.querySelector<HTMLElement>(ENABLED)?.focus(),
            );
    });

    onMount(() => {
        if (props.sub) return;
        const onKeyDoc = (e: KeyboardEvent) => {
            if (e.key !== "Escape") return;
            e.stopImmediatePropagation();
            props.onClose();
        };
        const onDown = (e: Event) => {
            if (!ul.contains(e.target as Node)) props.onClose();
        };
        const t0 = performance.now();
        const onScroll = () => {
            if (performance.now() - t0 < 250) return;
            props.onClose();
        };
        if (props.handleEsc !== false) {
            document.addEventListener("keydown", onKeyDoc, true);
        }
        document.addEventListener("pointerdown", onDown);
        document.addEventListener("scroll", onScroll, {
            capture: true,
            passive: true,
        });
        onCleanup(() => {
            if (props.handleEsc !== false) {
                document.removeEventListener("keydown", onKeyDoc, true);
            }
            document.removeEventListener("pointerdown", onDown);
            document.removeEventListener("scroll", onScroll, {
                capture: true,
            });
        });
    });

    const openSub = (i: number, li: HTMLElement, immediate: boolean) => {
        clearT();
        const go = () => {
            subLi = li;
            setAnchor(li.getBoundingClientRect());
            setSubIdx(i);
        };
        if (immediate) go();
        else openT = window.setTimeout(go, SUB_OPEN_DELAY);
    };
    const closeSubSoon = () => {
        clearT();
        closeT = window.setTimeout(() => setSubIdx(-1), SUB_CLOSE_DELAY);
    };

    const pick = (it: CtxItem) => {
        it.action?.(props.open);
        props.onClose();
    };

    const onKey = (e: KeyboardEvent) => {
        const rows = [...ul.querySelectorAll<HTMLElement>(ENABLED)];
        const idx = rows.indexOf(document.activeElement as HTMLElement);
        const li = idx >= 0 ? rows[idx] : undefined;
        const it = li ? props.items[Number(li.dataset.i)] : undefined;
        const focusRow = (n: number) => rows[n]?.focus();
        switch (e.key) {
            case "ArrowDown":
                e.preventDefault();
                e.stopPropagation();
                setSubIdx(-1);
                focusRow(idx < 0 ? 0 : (idx + 1) % rows.length);
                return;
            case "ArrowUp":
                e.preventDefault();
                e.stopPropagation();
                setSubIdx(-1);
                focusRow(idx <= 0 ? rows.length - 1 : idx - 1);
                return;
            case "Home":
                e.preventDefault();
                e.stopPropagation();
                setSubIdx(-1);
                focusRow(0);
                return;
            case "End":
                e.preventDefault();
                e.stopPropagation();
                setSubIdx(-1);
                focusRow(rows.length - 1);
                return;
            case "ArrowRight":
                if (li && it?.children) {
                    e.preventDefault();
                    e.stopPropagation();
                    openSub(Number(li.dataset.i), li, true);
                    queueMicrotask(() =>
                        li
                            .querySelector<HTMLElement>(
                                ":scope > .ctx-sub " + ENABLED.slice(7),
                            )
                            ?.focus(),
                    );
                }
                return;
            case "ArrowLeft":
                if (props.sub && props.onArrowLeft) {
                    e.preventDefault();
                    e.stopPropagation();
                    props.onArrowLeft();
                }
                return;
            case "Enter":
            case " ":
                if (li) {
                    e.preventDefault();
                    e.stopPropagation();
                    li.click();
                }
                return;
            case "Tab":
                props.onClose();
                return;
        }
    };

    return (
        <ul
            ref={(n) => (ul = n)}
            class={props.sub ? "ctx-menu ctx-sub" : "ctx-menu"}
            role="menu"
            style={{ left: `${pos().left}px`, top: `${pos().top}px` }}
            onKeyDown={onKey}
            onPointerEnter={() => props.onSubEnter?.()}
            on:contextmenu={(e) => e.preventDefault()}
        >
            <For each={props.items}>
                {(it, i) =>
                    it.sep ? (
                        <li role="separator" class="ctx-sep" />
                    ) : (
                        <li
                            role="menuitem"
                            tabIndex={-1}
                            data-i={i()}
                            data-id={it.id}
                            classList={{
                                "ctx-item": true,
                                danger: !!it.danger,
                            }}
                            aria-disabled={it.disabled || undefined}
                            aria-haspopup={it.children ? "menu" : undefined}
                            aria-expanded={
                                it.children ? subIdx() === i() : undefined
                            }
                            onPointerEnter={(e) => {
                                if (it.disabled || !it.children) {
                                    clearT();
                                    setSubIdx(-1);
                                    return;
                                }
                                clearT();
                                openSub(i(), e.currentTarget, false);
                            }}
                            onPointerLeave={(e) => {
                                if (
                                    subIdx() === i() &&
                                    !e.currentTarget.contains(
                                        e.relatedTarget as Node | null,
                                    )
                                )
                                    closeSubSoon();
                            }}
                            onClick={(e) => {
                                if (it.disabled) return;
                                if (it.children) {
                                    if (subIdx() === i()) setSubIdx(-1);
                                    else openSub(i(), e.currentTarget, true);
                                } else pick(it);
                            }}
                        >
                            <span class="ctx-check">
                                {it.checked ? "✓" : ""}
                            </span>
                            <span class="ctx-label">{it.label}</span>
                            <Show when={it.hint}>
                                <kbd class="ctx-hint">{it.hint}</kbd>
                            </Show>
                            <Show when={it.children}>
                                <span class="ctx-sub-arrow">▸</span>
                            </Show>
                            <Show when={it.children && subIdx() === i()}>
                                <MenuLevel
                                    sub
                                    items={it.children ?? []}
                                    open={props.open}
                                    onClose={props.onClose}
                                    place={(w, h) =>
                                        placeSubmenu(
                                            anchor()!,
                                            w,
                                            h,
                                            vw(),
                                            vh(),
                                        )
                                    }
                                    onArrowLeft={() => {
                                        setSubIdx(-1);
                                        queueMicrotask(() => subLi?.focus());
                                    }}
                                    onSubEnter={clearT}
                                />
                            </Show>
                        </li>
                    )
                }
            </For>
        </ul>
    );
}

export default function ContextMenu(props: {
    open: CtxOpen;
    items: CtxItem[];
    onClose(): void;
    autofocus?: boolean;
    handleEsc?: boolean;
}) {
    return (
        <Portal>
            <MenuLevel
                items={props.items}
                open={props.open}
                onClose={props.onClose}
                autofocus={props.autofocus ?? true}
                handleEsc={props.handleEsc}
                place={(w, h) =>
                    placeMenu(props.open.x, props.open.y, w, h, vw(), vh())
                }
            />
        </Portal>
    );
}

export interface CtxMenuOpts {
    snapshot?(e: MouseEvent, base: CtxOpen): Partial<CtxOpen> | null;
    bypass?(e: MouseEvent): boolean;
    onOpen?(o: CtxOpen): void;
    onClose?(): void;
    /** false 时由宿主统一 EscStack 接管 Esc；默认 true 供独立挂载使用 */
    handleEsc?: boolean;
}

export function useContextMenu(
    build: (o: CtxOpen) => CtxItem[],
    opts: CtxMenuOpts = {},
) {
    const [o, setO] = createSignal<CtxOpen | null>(null);
    let prev: Element | null = null;
    const onContextMenu = (e: MouseEvent) => {
        if (opts.bypass?.(e)) return;
        const base: CtxOpen = {
            x: e.clientX,
            y: e.clientY,
            selection: window.getSelection()?.toString() ?? "",
            target: e.target,
        };
        const ext = opts.snapshot?.(e, base);
        if (ext === null) return;
        e.preventDefault();
        prev = document.activeElement;
        const next = { ...base, ...ext };
        setO(next);
        opts.onOpen?.(next);
    };
    const close = () => {
        if (o() === null) return;
        setO(null);
        (prev as HTMLElement | null)?.focus?.();
        prev = null;
        opts.onClose?.();
    };
    const menu = () => (
        <Show when={o()} keyed>
            {(v) => (
                <ContextMenu
                    open={v}
                    items={build(v)}
                    onClose={close}
                    handleEsc={opts.handleEsc}
                />
            )}
        </Show>
    );
    return { onContextMenu, menu, close, isOpen: () => o() !== null };
}

/** 命令显示名：title 经 i18n t-path 解析，未命中时回退 id。 */
export function cmdLabel(c: { id: string; title: string }): string {
    return tPath(c.title) ?? c.id;
}

export interface MenuBuildOpts {
    label?(cmd: Command<CmdCtx>, ctx: CmdCtx): string | undefined;
    hint?(cmd: Command<CmdCtx>, ctx: CmdCtx): string | undefined;
    onError?(cmd: Command<CmdCtx>, err: unknown): void;
}

export function menuItemsFor(
    reg: Registry<CmdCtx>,
    ctx: CmdCtx,
    opts: MenuBuildOpts = {},
): CtxItem[] {
    const vis = reg.visible(ctx);
    if (!vis.length) return [];
    const groups = new Map<string, Command<CmdCtx>[]>();
    for (const c of vis) {
        const sec = c.sec ?? "";
        const g = groups.get(sec);
        if (g) g.push(c);
        else groups.set(sec, [c]);
    }
    const orderedSecs = [
        ...SECTION_ORDER.filter((s) => groups.has(s)),
        ...[...groups.keys()].filter(
            (s) => !(SECTION_ORDER as readonly string[]).includes(s),
        ),
    ];
    const items: CtxItem[] = [];
    let gi = 0;
    for (const sec of orderedSecs) {
        if (gi++ > 0) items.push({ id: `sep-${sec}`, sep: true });
        for (const c of groups.get(sec)!) {
            items.push({
                id: c.id,
                label: opts.label?.(c, ctx) ?? cmdLabel(c),
                hint: opts.hint?.(c, ctx) ?? c.keys?.[0],
                disabled: !reg.isEnabled(c, ctx),
                action: () => {
                    void reg
                        .runUnchecked(c.id, ctx)
                        .catch((e) => opts.onError?.(c, e));
                },
            });
        }
    }
    return items;
}
