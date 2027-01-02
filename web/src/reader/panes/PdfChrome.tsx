/**
 * PDF 侧边辅助控件：统一左浮层目录/缩略图抽屉（PdfSidebar）与
 * 键盘唤起的双语检索/回退查找浮条（FindBar）。
 */

import {
    createEffect,
    createMemo,
    createSignal,
    For,
    onCleanup,
    onMount,
    Show,
    untrack,
} from "solid-js";
import type { DualChunk } from "../../api/client";
import type { PdfOutlineNode, PdfSession } from "../pdf/pdfSession";
import type { SeqPosMap } from "../pdf/pdfSeq";
import type { DocId } from "../logic/alignment";
import { startDrag } from "../logic/dragHandle";
import type { OverlayHost } from "../state/overlayHost";
import {
    searchBilingualChunks,
    type BilingualMatch,
} from "../logic/bilingualSearch";
import { t } from "../../i18n";
import Icon from "../../components/Icon";
import { interfaceScheme } from "../../theme/preferences";
import {
    clamp,
    FIND_STATE,
    findCountText,
    outlineColor,
    type FindCount,
} from "../logic/paneUtils";

export type SideTab = "outline" | "thumbs";

export const SIDE_WIDTH_KEY = "texlate.reader.sideWidth";
export const SIDE_WIDTH_DEFAULT = 240;
export const SIDE_WIDTH_MIN = 200;
export const SIDE_WIDTH_MAX = 520;
const SIDE_WIDTH_MAX_RATIO = 0.6;
const SIDE_KEY_STEP = 16;
const SIDE_KEY_STEP_SHIFT = 40;
const THUMB_W_MIN = 136;
const THUMB_W_MAX = 360;
const THUMB_SETTLE_MS = 120;

export const maxSideWidth = (viewportWidth = window.innerWidth): number => {
    const vw =
        Number.isFinite(viewportWidth) && viewportWidth > 0
            ? viewportWidth
            : SIDE_WIDTH_MAX / SIDE_WIDTH_MAX_RATIO;
    return Math.min(SIDE_WIDTH_MAX, Math.floor(vw * SIDE_WIDTH_MAX_RATIO));
};

export const clampSideWidth = (
    width: number,
    viewportWidth = window.innerWidth,
): number => {
    const hi = maxSideWidth(viewportWidth);
    const lo = Math.min(SIDE_WIDTH_MIN, hi);
    return clamp(Math.round(width), lo, hi);
};

export const thumbWidthFor = (sideWidth: number): number =>
    clamp(Math.round(sideWidth - 64), THUMB_W_MIN, THUMB_W_MAX);

const readSavedSideWidth = (): number | null => {
    try {
        const raw = localStorage.getItem(SIDE_WIDTH_KEY);
        if (raw == null) return null;
        const n = Number(raw);
        return Number.isFinite(n) ? n : null;
    } catch {
        return null;
    }
};

const writeSavedSideWidth = (width: number): void => {
    try {
        localStorage.setItem(
            SIDE_WIDTH_KEY,
            String(clampSideWidth(width, window.innerWidth)),
        );
    } catch {
        /* 忽略 storage 限制 */
    }
};

// PdfSidebar 作为标准层注册进 overlayHost.EscStack，删除 13 选择器 OVERLAY_SEL 与自建 Escape keydown。

// ================================================================ PDF.js 滚动抑制

const savedScrollMatch = new WeakMap<object, (...args: unknown[]) => void>();

/** 双语跳转高亮时抑制 PDFFindController 自动滚离目标页，关闭或回退查找时恢复。 */
export function setPdfFindScrollSuppressed(
    fc: object | null | undefined,
    suppressed: boolean,
): void {
    if (!fc) return;
    const target = fc as {
        scrollMatchIntoView?: (...args: unknown[]) => void;
    };
    if (suppressed) {
        if (
            !savedScrollMatch.has(fc) &&
            typeof target.scrollMatchIntoView === "function"
        ) {
            savedScrollMatch.set(fc, target.scrollMatchIntoView);
            target.scrollMatchIntoView = () => {};
        }
        return;
    }
    const orig = savedScrollMatch.get(fc);
    if (orig) {
        target.scrollMatchIntoView = orig;
        savedScrollMatch.delete(fc);
    }
}

// ================================================================ 懒渲染缩略图条

function ThumbTile(props: {
    pageNum: number;
    selected: boolean;
    session: PdfSession;
    width: number;
    onPick(): void;
}) {
    let canvasEl!: HTMLCanvasElement;
    let hostEl!: HTMLDivElement;
    const [visible, setVisible] = createSignal(false);
    let renderedKey = "";
    let renderedDoc: unknown = null;

    onCleanup(() => {
        if (canvasEl) {
            canvasEl.width = 0;
            canvasEl.height = 0;
        }
    });

    onMount(() => {
        if (typeof IntersectionObserver !== "function") {
            setVisible(true);
            return;
        }
        const io = new IntersectionObserver(
            (entries) => {
                if (entries.some((e) => e.isIntersecting)) {
                    setVisible(true);
                    io.disconnect();
                }
            },
            { rootMargin: "200px 0px" },
        );
        io.observe(hostEl);
        onCleanup(() => io.disconnect());
    });

    createEffect(() => {
        if (!visible()) return;
        const doc = props.session.document();
        const epoch = props.session.themeEpoch();
        const thumbW = props.width;
        if (!doc) return;
        const key = `${props.pageNum}|${epoch}|${thumbW}`;
        if (renderedDoc === doc && renderedKey === key) return;

        let cancelled = false;
        let renderTask: { cancel(): void; promise: Promise<void> } | null =
            null;
        void doc
            .getPage(props.pageNum)
            .then((page) => {
                if (cancelled) return;
                const vp1 = page.getViewport({ scale: 1 });
                const scale = vp1.width > 0 ? thumbW / vp1.width : 0.2;
                const dpr = Math.min(window.devicePixelRatio || 1, 2);
                const vp = page.getViewport({ scale: scale * dpr });
                canvasEl.width = Math.max(1, Math.floor(vp.width));
                canvasEl.height = Math.max(1, Math.floor(vp.height));
                canvasEl.style.width = `${thumbW}px`;
                canvasEl.style.height = `${Math.round(vp.height / dpr)}px`;
                const ctx = canvasEl.getContext("2d");
                if (!ctx) return;
                renderTask = page.render({
                    canvasContext: ctx,
                    canvas: canvasEl,
                    viewport: vp,
                });
                return renderTask.promise.then(() => {
                    if (!cancelled) {
                        renderedDoc = doc;
                        renderedKey = key;
                    }
                });
            })
            .catch(() => {
                /* 取消渲染或卸载 */
            });

        onCleanup(() => {
            cancelled = true;
            try {
                renderTask?.cancel();
            } catch {
                /* 取消渲染异常可忽略 */
            }
        });
    });

    return (
        <div
            ref={(el) => (hostEl = el)}
            class="thumb-item"
            classList={{ selected: props.selected }}
        >
            <button
                type="button"
                class="thumb-btn"
                page-number={props.pageNum}
                onClick={() => props.onPick()}
            >
                <span class="thumb-canvas-wrap">
                    <canvas
                        ref={(el) => (canvasEl = el)}
                        width={props.width}
                        height={Math.round(props.width * 1.35)}
                    />
                </span>
                <span class="thumb-num">{props.pageNum}</span>
            </button>
        </div>
    );
}

// ================================================================ 递归大纲节点

function OutlineItem(props: {
    item: PdfOutlineNode;
    session: PdfSession;
    onJumpDest?(dest: unknown): void;
}) {
    const item = untrack(() => props.item);
    const [open, setOpen] = createSignal(true);
    const kids = () => item.items ?? [];
    const clickable = () => !!(item.dest || item.url);

    const go = () => {
        if (item.url) {
            window.open(item.url, "_blank", "noopener,noreferrer");
            return;
        }
        if (item.dest) {
            if (props.onJumpDest) {
                props.onJumpDest(item.dest);
            } else {
                void props.session.linkService
                    .goToDestination(item.dest as string | unknown[])
                    .catch(() => undefined);
            }
        }
    };

    return (
        <li>
            <div class="ol-row">
                <button
                    type="button"
                    class="ol-caret"
                    classList={{ off: !kids().length }}
                    aria-label={open() ? t.pane.collapse : t.pane.expand}
                    aria-expanded={kids().length ? open() : undefined}
                    disabled={!kids().length}
                    onClick={() => setOpen((v) => !v)}
                >
                    {kids().length ? (open() ? "▾" : "▸") : ""}
                </button>
                <button
                    type="button"
                    class="ol-item"
                    disabled={!clickable()}
                    style={{
                        "font-weight": item.bold ? "700" : undefined,
                        "font-style": item.italic ? "italic" : undefined,
                        color: outlineColor(item.color, {
                            dark: interfaceScheme() === "dark",
                        }),
                    }}
                    onClick={go}
                >
                    {item.title || "—"}
                </button>
            </div>
            <Show when={kids().length && open()}>
                <ul class="ol-list">
                    <For each={kids()}>
                        {(child) => (
                            <OutlineItem
                                item={child}
                                session={props.session}
                                onJumpDest={props.onJumpDest}
                            />
                        )}
                    </For>
                </ul>
            </Show>
        </li>
    );
}

// ================================================================ 统一左浮层抽屉（目录 / 缩略图）

export function PdfSidebar(props: {
    open: boolean;
    session(): PdfSession | null;
    onClose(): void;
    triggerEl?(): HTMLElement | undefined;
    overlay?: OverlayHost;
    onOutlineJump?(dest: unknown): void;
}) {
    const [tab, setTab] = createSignal<SideTab>("outline");
    const [viewportW, setViewportW] = createSignal(window.innerWidth);
    const initialW = clampSideWidth(
        readSavedSideWidth() ?? SIDE_WIDTH_DEFAULT,
        window.innerWidth,
    );
    const [sideWidth, setSideWidth] = createSignal(initialW);
    const [thumbWidth, setThumbWidth] = createSignal(thumbWidthFor(initialW));
    const [dragging, setDragging] = createSignal(false);
    let sideEl: HTMLElement | undefined;
    let thumbTimer = 0;
    let activeDragStop: (() => void) | null = null;

    const maxW = () => maxSideWidth(viewportW());
    const minW = () => Math.min(SIDE_WIDTH_MIN, maxW());

    const clearThumbTimer = () => {
        if (thumbTimer) {
            window.clearTimeout(thumbTimer);
            thumbTimer = 0;
        }
    };

    const settleThumbWidth = (width: number) => {
        clearThumbTimer();
        setThumbWidth(thumbWidthFor(width));
    };

    const scheduleThumbWidth = (width: number) => {
        clearThumbTimer();
        thumbTimer = window.setTimeout(() => {
            thumbTimer = 0;
            setThumbWidth(thumbWidthFor(width));
        }, THUMB_SETTLE_MS);
    };

    const resetSideWidth = () => {
        const next = clampSideWidth(SIDE_WIDTH_DEFAULT, viewportW());
        setSideWidth(next);
        settleThumbWidth(next);
        writeSavedSideWidth(next);
    };

    const onResizerDown = (e: PointerEvent) => {
        activeDragStop?.();
        const startX = e.clientX;
        const measured = sideEl?.getBoundingClientRect().width;
        const startW = measured && measured > 0 ? measured : sideWidth();
        const isRtl =
            sideEl != null && getComputedStyle(sideEl).direction === "rtl";
        const stop = startDrag(e, {
            onMove(ev) {
                const dx = isRtl ? startX - ev.clientX : ev.clientX - startX;
                setSideWidth(clampSideWidth(startW + dx, viewportW()));
            },
            onEnd() {
                activeDragStop = null;
                setDragging(false);
                const cur = sideWidth();
                settleThumbWidth(cur);
                writeSavedSideWidth(cur);
            },
        });
        if (!stop) return;
        activeDragStop = stop;
        setDragging(true);
    };

    const onResizerKeyDown = (e: KeyboardEvent) => {
        if (e.key === "Home") {
            e.preventDefault();
            resetSideWidth();
            return;
        }
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        const step = e.shiftKey ? SIDE_KEY_STEP_SHIFT : SIDE_KEY_STEP;
        const isRtl =
            sideEl != null && getComputedStyle(sideEl).direction === "rtl";
        const dir = (e.key === "ArrowLeft" ? -1 : 1) * (isRtl ? -1 : 1);
        const next = clampSideWidth(sideWidth() + dir * step, viewportW());
        setSideWidth(next);
        scheduleThumbWidth(next);
        writeSavedSideWidth(next);
    };

    onMount(() => {
        const onResize = () => {
            const vw = window.innerWidth;
            setViewportW(vw);
            const next = clampSideWidth(sideWidth(), vw);
            if (next !== sideWidth()) {
                setSideWidth(next);
                scheduleThumbWidth(next);
            }
        };
        window.addEventListener("resize", onResize);
        onCleanup(() => {
            activeDragStop?.();
            activeDragStop = null;
            window.removeEventListener("resize", onResize);
            clearThumbTimer();
        });
    });

    // 侧栏元素与触发钮统一交由 overlayHost 单一 pointerdown 与 EscStack 管理
    createEffect(() => {
        const ov = props.overlay;
        if (!ov) return;
        if (props.triggerEl) ov.setSidebarTriggerEl(props.triggerEl);
        if (!props.open) ov.setSidebarEl(undefined);
        onCleanup(() => {
            ov.setSidebarEl(undefined);
        });
    });

    const outline = () => props.session()?.outline() ?? null;
    const pageList = () => {
        const n = props.session()?.numPages() ?? 0;
        return Array.from({ length: n }, (_, i) => i + 1);
    };
    const curPage = () => props.session()?.pageNumber() ?? 1;

    const TABS: { key: SideTab; label: string }[] = [
        { key: "outline", label: t.pane.outline },
        { key: "thumbs", label: t.pane.thumbs },
    ];

    const tabLabel = () =>
        TABS.find((b) => b.key === tab())?.label ?? t.pane.outline;

    return (
        <Show when={props.open}>
            <aside
                ref={(el) => {
                    sideEl = el;
                    props.overlay?.setSidebarEl(el);
                }}
                class="pane-side"
                style={{ width: `${sideWidth()}px` }}
                aria-label={tabLabel()}
            >
                <div class="side-head">
                    <div class="side-tabs" role="tablist">
                        <For each={TABS}>
                            {(b) => (
                                <button
                                    type="button"
                                    role="tab"
                                    class="side-tab"
                                    classList={{ on: tab() === b.key }}
                                    aria-selected={tab() === b.key}
                                    onClick={() => setTab(b.key)}
                                >
                                    {b.label}
                                </button>
                            )}
                        </For>
                    </div>
                    <button
                        type="button"
                        class="side-close"
                        title={t.pane.close}
                        aria-label={t.pane.close}
                        onClick={() => {
                            props.onClose();
                            props.triggerEl?.()?.focus();
                        }}
                    >
                        <Icon name="close" size={13} />
                    </button>
                </div>
                <div class="side-scroll">
                    <Show
                        when={tab() === "outline" && props.session()}
                        fallback={
                            <Show
                                when={tab() === "outline"}
                                fallback={
                                    <Show when={props.session()}>
                                        {(s) => (
                                            <div class="side-thumbs">
                                                <For each={pageList()}>
                                                    {(n) => (
                                                        <ThumbTile
                                                            pageNum={n}
                                                            selected={
                                                                curPage() === n
                                                            }
                                                            session={s()}
                                                            width={thumbWidth()}
                                                            onPick={() =>
                                                                s().gotoPage(n)
                                                            }
                                                        />
                                                    )}
                                                </For>
                                            </div>
                                        )}
                                    </Show>
                                }
                            >
                                <p class="side-empty muted">
                                    {t.pane.noOutline}
                                </p>
                            </Show>
                        }
                    >
                        {(s) => (
                            <div class="side-body">
                                <Show
                                    when={outline()?.length ? outline() : null}
                                    keyed
                                    fallback={
                                        <p class="side-empty muted">
                                            {t.pane.noOutline}
                                        </p>
                                    }
                                >
                                    {(items) => (
                                        <ul class="ol-list ol-root">
                                            <For each={items}>
                                                {(item) => (
                                                    <OutlineItem
                                                        item={item}
                                                        session={s()}
                                                        onJumpDest={
                                                            props.onOutlineJump
                                                        }
                                                    />
                                                )}
                                            </For>
                                        </ul>
                                    )}
                                </Show>
                            </div>
                        )}
                    </Show>
                </div>
                <div
                    class="side-resizer"
                    classList={{ dragging: dragging() }}
                    role="separator"
                    tabIndex={0}
                    aria-orientation="vertical"
                    aria-label={t.pane.sideResizer}
                    aria-valuenow={sideWidth()}
                    aria-valuemin={minW()}
                    aria-valuemax={maxW()}
                    title={t.pane.sideResizerTip}
                    onPointerDown={onResizerDown}
                    onKeyDown={onResizerKeyDown}
                    onDblClick={resetSideWidth}
                />
            </aside>
        </Show>
    );
}

// ================================================================ FindBar（双语检索 + PDF.js 回退）

export interface EventBusLike {
    on(ev: string, fn: (e: object) => void): void;
    off(ev: string, fn: (e: object) => void): void;
    dispatch(ev: string, data: object): void;
}

export interface FindQuerySeed {
    text: string;
    seq: number;
}

export function FindBar(props: {
    eventBus(): EventBusLike | null | undefined;
    open: boolean;
    inputRef?(el: HTMLInputElement): void;
    onClose(): void;
    /** 存在非空 chunks 时启用双语全文检索，否则回退 PDF.js 原生查找 */
    chunks?: readonly DualChunk[];
    seqpos?: SeqPosMap | null;
    activeSide?: DocId;
    querySeed?: FindQuerySeed | null;
    onJumpMatch?(match: BilingualMatch, query: string): void;
    onHighlightPdf?(query: string): void;
    onBeforeFallbackFind?(): void;
}) {
    const [query, setQuery] = createSignal("");
    const [activeIdx, setActiveIdx] = createSignal(0);
    const [count, setCount] = createSignal<FindCount | null>(null);
    const [state, setState] = createSignal<number | null>(null);

    let debTimer = 0;
    let hasJumped = false;
    let lastSeedSeq = -1;
    const rowRefs = new Map<number, HTMLButtonElement>();
    const DEBOUNCE_MS = 250;
    onCleanup(() => window.clearTimeout(debTimer));

    const bilingualOn = () => (props.chunks?.length ?? 0) > 0;
    const matches = createMemo<BilingualMatch[]>(() => {
        if (!props.open || !bilingualOn()) return [];
        const q = query().trim();
        if (!q) return [];
        return searchBilingualChunks(props.chunks, q, {
            seqpos: props.seqpos,
            activeSide: props.activeSide,
        });
    });

    const emitFallback = (type?: string, findPrevious = false) => {
        window.clearTimeout(debTimer);
        debTimer = 0;
        const bus = props.eventBus();
        if (!bus || !props.open) return;
        props.onBeforeFallbackFind?.();
        bus.dispatch("find", {
            type,
            query: query(),
            phraseSearch: true,
            caseSensitive: false,
            entireWord: false,
            highlightAll: true,
            matchDiacritics: false,
            findPrevious,
        });
    };

    const emitDebounced = () => {
        window.clearTimeout(debTimer);
        const q = query().trim();
        const bus = props.eventBus();
        if (!q) {
            setCount({ current: 0, total: 0 });
            setState(bilingualOn() ? FIND_STATE.found : null);
            if (bilingualOn()) props.onHighlightPdf?.("");
            return;
        }
        if (bilingualOn()) {
            if (matches().length > 0) {
                setCount({ current: 0, total: 0 });
                setState(FIND_STATE.found);
            } else if (bus) {
                setCount({ current: 0, total: 0 });
                setState(FIND_STATE.pending);
            } else {
                setCount({ current: 0, total: 0 });
                setState(FIND_STATE.notFound);
            }
            debTimer = window.setTimeout(() => {
                debTimer = 0;
                if (props.open) props.onHighlightPdf?.(q);
            }, DEBOUNCE_MS);
            return;
        }
        if (!bus) {
            setCount({ current: 0, total: 0 });
            setState(FIND_STATE.notFound);
            return;
        }
        setCount({ current: 0, total: 0 });
        setState(FIND_STATE.pending);
        debTimer = window.setTimeout(() => emitFallback(), DEBOUNCE_MS);
    };

    const scrollRowIntoView = (idx: number) => {
        queueMicrotask(() =>
            rowRefs.get(idx)?.scrollIntoView?.({ block: "nearest" }),
        );
    };

    const jumpTo = (idx: number) => {
        const list = matches();
        const item = list[idx];
        if (!item) return;
        setActiveIdx(idx);
        hasJumped = true;
        scrollRowIntoView(idx);
        props.onJumpMatch?.(item, query().trim());
    };

    const stepMatch = (prev: boolean) => {
        window.clearTimeout(debTimer);
        debTimer = 0;
        const list = matches();
        if (list.length > 0) {
            let next: number;
            if (!hasJumped) {
                next = prev ? list.length - 1 : 0;
            } else {
                next = prev
                    ? (activeIdx() - 1 + list.length) % list.length
                    : (activeIdx() + 1) % list.length;
            }
            jumpTo(next);
            return;
        }
        emitFallback("again", prev);
    };

    // query 变化时重置双语列表选中索引
    createEffect(() => {
        query();
        setActiveIdx(0);
        hasJumped = false;
    });

    // eventBus 监听绑定与卸载
    createEffect(() => {
        const bus = props.eventBus();
        if (!bus) return;
        const onCount = (e: object) =>
            setCount((e as { matchesCount: FindCount }).matchesCount);
        const onState = (e: object) => {
            const d = e as { state: number; matchesCount?: FindCount };
            setState(d.state);
            if (d.matchesCount) setCount(d.matchesCount);
        };
        bus.on("updatefindmatchescount", onCount);
        bus.on("updatefindcontrolstate", onState);
        onCleanup(() => {
            bus.off("updatefindmatchescount", onCount);
            bus.off("updatefindcontrolstate", onState);
        });
    });

    const close = () => {
        window.clearTimeout(debTimer);
        debTimer = 0;
        props.eventBus()?.dispatch("findbarclose", {});
        setCount(null);
        setState(null);
        props.onClose();
    };

    // 合并 open / querySeed / eventBus 状态机，确保切窗格清旧计数并按需重派发
    let wasOpen = false;
    let prevBus: EventBusLike | null | undefined = undefined;
    createEffect(() => {
        const nowOpen = props.open;
        const seed = props.querySeed;
        const bus = props.eventBus();
        untrack(() => {
            const busChanged = prevBus !== undefined && bus !== prevBus;
            prevBus = bus;
            let seeded = false;
            if (seed && seed.seq !== lastSeedSeq) {
                lastSeedSeq = seed.seq;
                setQuery(seed.text);
                setActiveIdx(0);
                hasJumped = false;
                seeded = true;
            }
            if (busChanged) {
                window.clearTimeout(debTimer);
                debTimer = 0;
                setCount(null);
                setState(null);
            }
            if (!nowOpen) {
                if (wasOpen) {
                    window.clearTimeout(debTimer);
                    debTimer = 0;
                    setCount(null);
                    setState(null);
                }
                wasOpen = false;
                return;
            }
            const runImmediateFind = (q: string) => {
                if (bilingualOn()) {
                    setState(
                        matches().length > 0
                            ? FIND_STATE.found
                            : bus
                              ? FIND_STATE.pending
                              : FIND_STATE.notFound,
                    );
                    if (bus) props.onHighlightPdf?.(q);
                } else if (bus) {
                    setState(FIND_STATE.pending);
                    emitFallback();
                } else {
                    setState(FIND_STATE.notFound);
                }
            };
            const q = query().trim();
            if (seeded) {
                emitDebounced();
            } else if ((!wasOpen || busChanged) && q) {
                runImmediateFind(q);
            }
            wasOpen = true;
        });
    });

    const onKeyDown = (e: KeyboardEvent) => {
        if (e.key === "Enter") {
            e.preventDefault();
            stepMatch(e.shiftKey);
        }
    };

    const countLabel = () => {
        const q = query().trim();
        if (!q) return "";
        const list = matches();
        if (list.length > 0) return `${activeIdx() + 1} / ${list.length}`;
        if (state() === FIND_STATE.pending) return "";
        if (bilingualOn()) {
            const fb = findCountText(state(), count(), "");
            return fb || t.pane.findNone;
        }
        return findCountText(state(), count(), t.pane.findNone);
    };

    const notFound = () => {
        const q = query().trim();
        if (!q) return false;
        if (matches().length > 0) return false;
        if (state() === FIND_STATE.pending) return false;
        if (bilingualOn()) {
            return !(
                count() &&
                count()!.total > 0 &&
                state() !== FIND_STATE.notFound
            );
        }
        return state() === FIND_STATE.notFound;
    };

    return (
        <Show when={props.open}>
            <div class="findbar" role="search">
                <div class="fb-row">
                    <input
                        ref={(el) => props.inputRef?.(el)}
                        type="text"
                        class="fb-input"
                        classList={{ notfound: notFound() }}
                        placeholder={t.pane.findPlaceholder}
                        aria-label={t.pane.find}
                        value={query()}
                        onInput={(e) => {
                            setQuery(e.currentTarget.value);
                            emitDebounced();
                        }}
                        onKeyDown={onKeyDown}
                    />
                    <span class="fb-count" aria-live="polite">
                        {countLabel()}
                    </span>
                    <button
                        type="button"
                        class="fb-btn"
                        title={t.pane.findPrev}
                        aria-label={t.pane.findPrev}
                        disabled={!query().trim()}
                        onClick={() => stepMatch(true)}
                    >
                        <Icon name="arrowUp" size={14} />
                    </button>
                    <button
                        type="button"
                        class="fb-btn"
                        title={t.pane.findNext}
                        aria-label={t.pane.findNext}
                        disabled={!query().trim()}
                        onClick={() => stepMatch(false)}
                    >
                        <Icon name="arrowDown" size={14} />
                    </button>
                    <button
                        type="button"
                        class="fb-btn"
                        title={t.pane.findClose}
                        aria-label={t.pane.findClose}
                        onClick={close}
                    >
                        <Icon name="close" size={14} />
                    </button>
                </div>
                <Show when={matches().length > 0}>
                    <div
                        class="fb-results"
                        role="listbox"
                        aria-label={t.pane.find}
                    >
                        <For each={matches()}>
                            {(m, i) => (
                                <button
                                    ref={(el) => {
                                        rowRefs.set(i(), el);
                                        onCleanup(() => {
                                            if (rowRefs.get(i()) === el)
                                                rowRefs.delete(i());
                                        });
                                    }}
                                    type="button"
                                    role="option"
                                    class="fb-hit-row"
                                    classList={{ active: i() === activeIdx() }}
                                    aria-selected={i() === activeIdx()}
                                    onClick={() => jumpTo(i())}
                                >
                                    <span class="fb-hit-page">
                                        {m.page != null
                                            ? `P.${m.page}`
                                            : `#${m.seq + 1}`}
                                    </span>
                                    <span class="fb-hit-snip">
                                        {m.snippet.slice(0, m.matchStart)}
                                        <mark class="fb-hit-mark">
                                            {m.snippet.slice(
                                                m.matchStart,
                                                m.matchEnd,
                                            )}
                                        </mark>
                                        {m.snippet.slice(m.matchEnd)}
                                    </span>
                                </button>
                            )}
                        </For>
                    </div>
                </Show>
            </div>
        </Show>
    );
}
