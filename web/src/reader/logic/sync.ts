// 双栏滚动同步引擎 + 跳回栈 —— 跨 pane 契约见 docs/spec/reader-alignment.md。
// 核心纯 TS、框架无关（onPaneScroll / NavStack 消费 SolidJS 原语）：
//   - 20% 焦点线、viewport 字段保持锚点屏幕高度
//   - ignoreTop 250ms TTL + 双 rAF 自动清理（防止程序跳转未吐 scroll 时
//     残留脏项误吞下一次真实用户滚动）
//   - rAF + pendingSrc 合帧丢弃过期滚动
//   - 统一配对 NavStack（单栈记录单侧或双侧跳转，back/fwd 绝不篡改 pre/post）

import { createSignal, onCleanup } from "solid-js";

import type { DocId, Pos, PosMap, Side } from "./alignment";
import { clamp } from "./paneUtils";

export type { Pos, PosMap, Side };

export interface PageGeom {
    page: number;
    top: number;
    height: number;
}

/** 一个可同步窗格：滚动容器 + 按页/块的几何表 */
export interface PaneLike {
    readonly el: HTMLElement;
    readonly side: Side;
    pages(): PageGeom[];
}

const FOCUS_LINE = 0.2;
const IGNORE_TOP_TTL_MS = 250;

/** rAF 单发调度（无 rAF 环境退 16ms setTimeout——jsdom/SSR 兜底） */
export const raf: (cb: FrameRequestCallback) => void =
    typeof requestAnimationFrame === "function"
        ? (cb) => requestAnimationFrame(cb)
        : (cb) => void setTimeout(() => cb(performance.now()), 16);

/** 分片时间盒——chunk-pane 族渲染每段数 ms，40ms/帧保对侧窗格可交互 */
const SLICE_MS = 40;

/** 时间盒分片遍历：每片 ≤SLICE_MS，片间 rAF 让帧；isCancelled 置位即收 */
export async function forEachSliced<T>(
    items: readonly T[],
    fn: (item: T) => void,
    isCancelled: () => boolean,
): Promise<void> {
    let i = 0;
    while (i < items.length && !isCancelled()) {
        const deadline = performance.now() + SLICE_MS;
        do {
            fn(items[i++]);
        } while (i < items.length && performance.now() < deadline);
        if (i < items.length) {
            await new Promise<void>((r) => raf(() => r()));
        }
    }
}

/** scroll → cb 的被动监听：effect 体内调用，随所属作用域 onCleanup 卸 */
export function onPaneScroll(el: HTMLElement, cb: () => void): void {
    el.addEventListener("scroll", cb, { passive: true });
    onCleanup(() => el.removeEventListener("scroll", cb));
}

/** 焦点行 = scrollTop + 20% 视口高；返回所在页 + 页内 fraction + 视口位置（可选覆盖 scrollTop 用于预测平滑滚动落点）。 */
export function capturePos(pane: PaneLike, scrollTop?: number): Pos {
    const el = pane.el;
    const t = scrollTop ?? el.scrollTop;
    const h = el.clientHeight;
    const focus = t + h * FOCUS_LINE;
    const pages = pane.pages();
    let lo = 0;
    let hi = pages.length;
    while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (pages[mid]!.top <= focus) lo = mid + 1;
        else hi = mid;
    }
    const p = pages[lo - 1] ?? pages[0];
    if (!p) return { page: 1, fraction: 0 };
    const y = Math.min(Math.max(focus, p.top), p.top + p.height);
    return {
        page: p.page,
        fraction: p.height > 0 ? (y - p.top) / p.height : 0,
        viewport: h > 0 ? (y - t) / h : 0,
    };
}

/** jump() 会写出的 scrollTop（不落地，用于漂移检测/测试） */
export function scrollTopFor(pane: PaneLike, pos: Pos): number | null {
    const pages = pane.pages();
    let p: PageGeom | undefined = pages[Math.round(pos.page) - 1];
    if (p?.page !== pos.page) p = pages.find((pg) => pg.page === pos.page);
    if (!p) return null;
    return (
        p.top +
        pos.fraction * p.height -
        (pos.viewport ?? 0) * pane.el.clientHeight
    );
}

const SMOOTH_MAX_VIEWPORTS = 1.5;

/** 目标位于当前位置 ±1.5 视口内且允许动效时启动平滑滚动并返回目标 scrollTop；否则返回 null 由调用方瞬时跳转。 */
export function trySmoothScrollTop(
    el: HTMLElement,
    targetTop: number,
    reduceMotion: boolean,
): number | null {
    if (
        reduceMotion ||
        !Number.isFinite(targetTop) ||
        !(el.clientHeight > 0) ||
        !(el.scrollHeight > el.clientHeight) ||
        typeof el.scrollTo !== "function"
    ) {
        return null;
    }
    const top = Math.min(
        Math.max(targetTop, 0),
        el.scrollHeight - el.clientHeight,
    );
    const delta = Math.abs(top - el.scrollTop);
    if (delta <= 1 || delta > el.clientHeight * SMOOTH_MAX_VIEWPORTS) {
        return null;
    }
    el.scrollTo({ top, behavior: "smooth" });
    return top;
}

export function jumpTo(pane: PaneLike, pos: Pos): void {
    const top = scrollTopFor(pane, pos);
    if (top === null) return;
    pane.el.scrollTop = top;
}

export interface ChunkGeom {
    pages(): PageGeom[];
    rebind(): void;
    invalidate(): void;
    dispose(): void;
}

export function bindChunkGeom(
    scroller: () => HTMLElement,
    body: () => HTMLElement,
): ChunkGeom {
    let els: HTMLElement[] = [];
    let cache: PageGeom[] | null = null;
    const invalidate = () => {
        cache = null;
    };
    const ro =
        typeof ResizeObserver === "function"
            ? new ResizeObserver(invalidate)
            : null;
    const mo =
        typeof MutationObserver === "function"
            ? new MutationObserver(() => rebind())
            : null;

    function rebind() {
        const b = body();
        els = [...b.querySelectorAll<HTMLElement>("[data-chunk]")];
        cache = null;
        ro?.disconnect();
        ro?.observe(scroller());
        ro?.observe(b);
        mo?.disconnect();
        mo?.observe(b, { childList: true });
    }

    return {
        pages() {
            return (cache ??= els.map((el, i) => ({
                page: i + 1,
                top: el.offsetTop,
                height: el.offsetHeight,
            })));
        },
        rebind,
        invalidate() {
            cache = null;
            if (!mo) rebind();
        },
        dispose() {
            ro?.disconnect();
            mo?.disconnect();
        },
    };
}

export interface ChunkPaneHandle extends PaneLike {
    gotoPage?(n: number): void;
    capture(): Pos;
    jump(pos: Pos, viewportFrac?: number): void;
    scrollTopFor(pos: Pos): number | null;
    setFontSize?(px: number): void;
    gotoAnchor?(id: string): { pre: Pos; post: Pos } | null;
}

export function makeChunkPaneHandle(opts: {
    side: DocId;
    scroller: () => HTMLElement;
    body: () => HTMLElement;
    geom: { pages(): PageGeom[] };
}): ChunkPaneHandle {
    return {
        side: opts.side,
        get el() {
            return opts.scroller();
        },
        pages(): PageGeom[] {
            return opts.geom.pages();
        },
        capture() {
            return capturePos(this);
        },
        gotoPage(n) {
            jumpTo(this, { page: n, fraction: 0, viewport: 0 });
        },
        jump(pos, viewportFrac) {
            if (viewportFrac != null && Number.isFinite(viewportFrac)) {
                jumpTo(this, {
                    ...pos,
                    viewport: Math.min(Math.max(viewportFrac, 0.12), 0.78),
                });
                return;
            }
            jumpTo(this, pos);
        },
        scrollTopFor(pos) {
            return scrollTopFor(this, pos);
        },
        setFontSize(px) {
            opts.body().style.fontSize = `${px}px`;
        },
    };
}

interface IgnoreRec {
    top: number;
    until: number;
}

/** 键盘滚动意图按键集合（触发时解除跳后静音锁） */
const NAV_SCROLL_KEYS = new Set([
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "PageUp",
    "PageDown",
    "Home",
    "End",
    " ",
    "Spacebar",
]);

export class SyncEngine {
    syncing = true;
    private dead = false;
    private jumpHeld = false;
    private drift = 0;
    private driftSrc: PaneLike | null = null;
    private lastSrcTop = 0;
    private scheduled = false;
    private pendingSrc: PaneLike | null = null;
    private ignoreTop = new WeakMap<HTMLElement, IgnoreRec>();
    private disposers: (() => void)[] = [];

    constructor(
        private A: PaneLike,
        private B: PaneLike,
        private map: PosMap,
        private navHoldUntil?: () => number,
    ) {
        for (const p of [A, B]) {
            // 构造期缓存 DOM 元素，避免卸载阶段调用 handle.el getter（如 PdfPane 已清 session）抛错中断 SolidJS 清理
            const el = p.el;
            const listener = () => this.onScroll(p);
            const onUserIntent = () => this.releaseOnUserIntent(p);
            const onKeyDown = (e: Event) => {
                const key = (e as KeyboardEvent | undefined)?.key;
                if (typeof key === "string" && NAV_SCROLL_KEYS.has(key)) {
                    this.releaseOnUserIntent(p);
                }
            };
            el.addEventListener("scroll", listener, { passive: true });
            for (const ev of ["wheel", "touchstart", "pointerdown"] as const) {
                el.addEventListener(ev, onUserIntent, {
                    passive: true,
                    capture: true,
                });
            }
            el.addEventListener("keydown", onKeyDown, {
                passive: true,
                capture: true,
            });
            this.disposers.push(() => {
                el.removeEventListener("scroll", listener);
                for (const ev of [
                    "wheel",
                    "touchstart",
                    "pointerdown",
                ] as const) {
                    el.removeEventListener(ev, onUserIntent, {
                        capture: true,
                    });
                }
                el.removeEventListener("keydown", onKeyDown, {
                    capture: true,
                });
            });
        }
    }

    dispose() {
        this.dead = true;
        const ds = this.disposers;
        this.disposers = [];
        for (const d of ds) d();
    }

    get navMuted(): boolean {
        return (this.navHoldUntil?.() ?? 0) > performance.now();
    }

    private resetDrift() {
        this.drift = 0;
        this.driftSrc = null;
        this.lastSrcTop = 0;
    }

    private releaseOnUserIntent(src: PaneLike) {
        if (!this.jumpHeld) return;
        this.jumpHeld = false;
        this.resetDrift();
        if (this.dead || !this.syncing) return;
        // 解除挂起瞬间预捕获滚动前视差，首帧即可平滑跟滚（零首帧冻结、零猛拉）
        const dst = src === this.A ? this.B : this.A;
        const wanted = scrollTopFor(dst, this.map(capturePos(src), src.side));
        if (wanted === null) return;
        const d = dst.el.scrollTop - wanted;
        if (Math.abs(d) < 1) return;
        this.drift = d;
        this.driftSrc = src;
        this.lastSrcTop = src.el.scrollTop;
    }

    /** 句级/锚点跳转后挂起反向同步，直到用户主动滚动/滚轮/触控/按键才解除 */
    holdAfterJump() {
        this.jumpHeld = true;
        this.resetDrift();
    }

    /** 显式解除跳后挂起锁（如 [ / ] 翻页或工具栏跳页时立即恢复双向同步） */
    releaseJumpHold() {
        this.jumpHeld = false;
        this.resetDrift();
    }

    private armIgnore(el: HTMLElement) {
        const rec: IgnoreRec = {
            top: el.scrollTop,
            until: performance.now() + IGNORE_TOP_TTL_MS,
        };
        this.ignoreTop.set(el, rec);
        // 2 拍 rAF 自动清理：浏览器若未对程序 scrollTop 派发 scroll 事件，
        // 避免陈旧 ignoreTop 误吞后续真实用户滚动
        raf(() =>
            raf(() => {
                if (this.ignoreTop.get(el) === rec) this.ignoreTop.delete(el);
            }),
        );
    }

    /** 立即把 dst 对齐到 src 当前位置（开同步、模式切换、初次挂载后用） */
    alignNow(src: PaneLike) {
        this.jumpHeld = false;
        this.resetDrift();
        const dst = src === this.A ? this.B : this.A;
        const target = this.map(capturePos(src), src.side);
        jumpTo(dst, target);
        this.armIgnore(dst.el);
    }

    private onScroll(src: PaneLike) {
        if (this.dead || !this.syncing || this.navMuted || this.jumpHeld)
            return;
        const it = this.ignoreTop.get(src.el);
        if (it !== undefined) {
            this.ignoreTop.delete(src.el);
            if (
                performance.now() <= it.until &&
                Math.abs(src.el.scrollTop - it.top) < 1
            )
                return;
        }
        this.pendingSrc = src;
        if (this.scheduled) return;
        this.scheduled = true;
        raf(() => {
            this.scheduled = false;
            const s = this.pendingSrc;
            this.pendingSrc = null;
            if (
                !s ||
                this.dead ||
                !this.syncing ||
                this.navMuted ||
                this.jumpHeld
            )
                return;
            const pos = capturePos(s);
            const dst = s === this.A ? this.B : this.A;
            const target = this.map(pos, s.side);
            const wanted = scrollTopFor(dst, target);
            if (wanted === null) return;
            // 跳后用户滚动按累计距离指数衰减预捕获视差，平滑收敛到 1D 折线
            if (this.driftSrc !== null) {
                if (s !== this.driftSrc) {
                    this.resetDrift();
                } else {
                    const dist = Math.abs(s.el.scrollTop - this.lastSrcTop);
                    this.lastSrcTop = s.el.scrollTop;
                    const blendPx = Math.max(s.el.clientHeight * 0.75, 320);
                    this.drift *= Math.exp(-dist / blendPx);
                    if (Math.abs(this.drift) < 1) this.resetDrift();
                }
            }
            const rawTop = wanted + this.drift;
            const nextTop =
                dst.el.scrollHeight >= dst.el.clientHeight
                    ? clamp(
                          rawTop,
                          0,
                          dst.el.scrollHeight - dst.el.clientHeight,
                      )
                    : rawTop;
            if (Math.abs(dst.el.scrollTop - nextTop) < 1) return;
            dst.el.scrollTop = nextTop;
            this.armIgnore(dst.el);
        });
    }
}

// ------------------------------------------------------------ 统一配对跳回栈（NavStack）

export type NavJumpSource = "link" | "outline" | "sentence" | "search";

export interface NavSidePos {
    pre: Pos;
    post: Pos;
}

export interface NavEntry {
    original?: NavSidePos;
    translated?: NavSidePos;
    source?: NavJumpSource;
}

export class NavStack {
    private entries: NavEntry[] = [];
    /** 指向当前已落地的跳转条目；-1 表示栈空或已退回全部跳转之前 */
    private idx = -1;
    private stamp: () => number;
    private bump: () => void;

    constructor() {
        const [stamp, setStamp] = createSignal(0);
        this.stamp = stamp;
        this.bump = () => setStamp((n) => n + 1);
    }

    /** 压入一次新跳转（截断 idx 之后的前进历史） */
    push(entry: NavEntry): void {
        if (!entry.original && !entry.translated) return;
        this.entries.length = this.idx + 1;
        this.entries.push(entry);
        this.idx = this.entries.length - 1;
        this.bump();
    }

    /** 将对侧镜像落点合并至当前栈顶条目（不新建重复记录） */
    patchTop(side: DocId, pos: NavSidePos): void {
        if (this.idx < 0) return;
        this.entries[this.idx] = { ...this.entries[this.idx]!, [side]: pos };
        this.bump();
    }

    canBack(): boolean {
        this.stamp();
        return this.idx >= 0;
    }

    canFwd(): boolean {
        this.stamp();
        return this.idx + 1 < this.entries.length;
    }

    topSource(): NavJumpSource | undefined {
        this.stamp();
        return this.idx >= 0 ? this.entries[this.idx]?.source : undefined;
    }

    /** 返回下一条待重跳记录的来源（退回栈底 idx === -1 时仍可读出首条来源） */
    nextSource(): NavJumpSource | undefined {
        this.stamp();
        return this.idx + 1 < this.entries.length
            ? this.entries[this.idx + 1]?.source
            : undefined;
    }

    /** 退回当前跳转：返回不可变条目快照（绝不原地篡改 pre/post） */
    back(): NavEntry | null {
        if (this.idx < 0) return null;
        const entry = this.entries[this.idx]!;
        this.idx--;
        this.bump();
        return entry;
    }

    /** 重跳下一条：返回不可变条目快照（绝不原地篡改 pre/post） */
    fwd(): NavEntry | null {
        if (this.idx + 1 >= this.entries.length) return null;
        this.idx++;
        const entry = this.entries[this.idx]!;
        this.bump();
        return entry;
    }

    /** 清空全部跳转历史 */
    clear(): void {
        if (this.entries.length === 0 && this.idx === -1) return;
        this.entries = [];
        this.idx = -1;
        this.bump();
    }

    snapshot(): { entries: NavEntry[]; idx: number } {
        return { entries: [...this.entries], idx: this.idx };
    }

    restore(entries: readonly NavEntry[], idx: number): void {
        this.entries = [...entries];
        this.idx = Math.min(Math.max(idx, -1), this.entries.length - 1);
        this.bump();
    }
}
