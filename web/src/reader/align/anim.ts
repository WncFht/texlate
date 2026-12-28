// anim —— 句对位动效层。
// 三件套：press 点击涟漪 / land 跨栏引导连线 / cancelLand 清场。
//
// 设计约束：
//   - 全部 position:fixed + transform/opacity —— 不触 textLayer 几何，零重排；
//     落句脉动由文档坐标内的 .sa-flash 承担，不再叠加易漂移的 fixed 擦入层。
//   - prefers-reduced-motion 全域降级——涟漪/连线均不产出，保留静态高亮与短促脉动。
//   - 单轨——land 在飞时新 land 立即清理旧连线，wheel/scroll 触发 cancelLand。

/** 落点元素 → 行级矩形组：逐行 getClientRects、按 (top,height) 圆整
    归行并集（同 sid 被 em/a 切成同行多片时取整段行幅）、滤掉零尺寸壳。 */
export function lineRects(els: Iterable<Element>): DOMRect[] {
    const rows = new Map<
        string,
        { top: number; left: number; right: number; height: number }
    >();
    for (const el of els) {
        for (const r of el.getClientRects()) {
            if (r.width < 2 || r.height < 2) continue;
            const k = `${Math.round(r.top)}|${Math.round(r.height)}`;
            const g = rows.get(k);
            if (g) {
                g.left = Math.min(g.left, r.left);
                g.right = Math.max(g.right, r.right);
            } else {
                rows.set(k, {
                    top: r.top,
                    left: r.left,
                    right: r.right,
                    height: r.height,
                });
            }
        }
    }
    return [...rows.values()]
        .sort((a, b) => a.top - b.top || a.left - b.left)
        .map((g) => new DOMRect(g.left, g.top, g.right - g.left, g.height));
}

export interface LandOptions {
    /** 刚触发程序化跳转的滚动容器；用于避开跳转自身派发的 scroll 事件误杀连线。 */
    scrollEl?: EventTarget | null;
    /** 是否为近距离平滑滚动；true 时待 scrollend 后再监听 scroll 取消。 */
    smooth?: boolean;
    /** 落点矩形的垂直预测偏移（px），平滑滚动期间指向目标落点而非当前帧位置。 */
    shiftY?: number;
}

export const prefersReducedMotion = (): boolean =>
    typeof matchMedia === "function" &&
    matchMedia("(prefers-reduced-motion: reduce)").matches;

const SVG_NS = "http://www.w3.org/2000/svg";
const RIPPLE_CLEAR_MS = 340;
export const ARC_TOTAL_MS = 500;

let arcSvg: SVGSVGElement | null = null;
let rippleEl: HTMLElement | null = null;
let landTimer = 0;
let dismissCleanup: (() => void) | null = null;
let scrollArmRaf = 0;

const scheduleRaf = (cb: () => void): number =>
    typeof requestAnimationFrame === "function"
        ? requestAnimationFrame(cb)
        : window.setTimeout(cb, 16);

const cancelRaf = (id: number): void => {
    if (!id) return;
    if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(id);
    else window.clearTimeout(id);
};

/** 优先挂载到带 data-page-theme 的阅读器根元素，使 fixed 动效继承当前纸色语义 token。 */
const fxHost = (): HTMLElement =>
    document.querySelector<HTMLElement>(".reader[data-page-theme]") ??
    document.body;

/** 点击 ack——源侧落点扩散环（~320ms scale+fade，纯 transform）。 */
export function press(x: number, y: number): void {
    if (prefersReducedMotion()) return;
    const d = document.createElement("div");
    d.className = "sa-ripple";
    d.style.left = `${x}px`;
    d.style.top = `${y}px`;
    fxHost().append(d);
    rippleEl = d;
    window.setTimeout(() => {
        d.remove();
        if (rippleEl === d) rippleEl = null;
    }, RIPPLE_CLEAR_MS);
}

/** 连线清场与监听解绑（不动涟漪——按下 ack 生命期自理，与连线并存）。 */
const clearLandFx = (): void => {
    window.clearTimeout(landTimer);
    landTimer = 0;
    dismissCleanup?.();
    dismissCleanup = null;
    arcSvg?.remove();
    arcSvg = null;
};

/** 全摘——连线 svg、监听与在飞涟漪（视图销毁或用户滚动时调用；新 land 只走 clearLandFx）。 */
export function cancelLand(): void {
    clearLandFx();
    rippleEl?.remove();
    rippleEl = null;
}

const armArcDismiss = (svg: SVGSVGElement, opts?: LandOptions): void => {
    const onDismiss = () => cancelLand();
    const listenOpts: AddEventListenerOptions = {
        capture: true,
        passive: true,
        once: true,
    };
    let scrollArmed = false;
    let scrollEndTarget: EventTarget | null = null;

    const armScroll = () => {
        if (arcSvg !== svg || scrollArmed) return;
        scrollArmed = true;
        window.addEventListener("scroll", onDismiss, listenOpts);
    };

    window.addEventListener("wheel", onDismiss, listenOpts);
    if (opts?.smooth && opts.scrollEl) {
        scrollEndTarget = opts.scrollEl;
        scrollEndTarget.addEventListener("scrollend", armScroll, {
            once: true,
            passive: true,
        });
    } else if (opts?.scrollEl) {
        // 跳过瞬时跳转在首帧绘制前派发的异步 scroll 事件，避免连线刚绘出即被销毁
        scrollArmRaf = scheduleRaf(() => {
            scrollArmRaf = 0;
            armScroll();
        });
    } else {
        armScroll();
    }

    dismissCleanup = () => {
        window.removeEventListener("wheel", onDismiss, { capture: true });
        if (scrollArmed) {
            window.removeEventListener("scroll", onDismiss, { capture: true });
            scrollArmed = false;
        }
        if (scrollEndTarget) {
            scrollEndTarget.removeEventListener("scrollend", armScroll);
            scrollEndTarget = null;
        }
        cancelRaf(scrollArmRaf);
        scrollArmRaf = 0;
    };
};

/** 落句引导连线（矩形版）——接收视口 DOMRect[]，供 PDF 叠加层与 DOM 行矩形共用。
    from=null（非点击跳如右键 gotoPeer）时只清理旧连线，不产出新弧线。 */
export function landRects(
    from: { x: number; y: number } | null,
    rects: readonly DOMRect[],
    opts?: LandOptions,
): void {
    clearLandFx();
    if (prefersReducedMotion()) return;
    if (!from || !rects.length) return;

    const shiftY = opts?.shiftY ?? 0;
    const targets =
        shiftY === 0
            ? rects
            : rects.map(
                  (r) => new DOMRect(r.left, r.top + shiftY, r.width, r.height),
              );
    // 跨页 seq 首行可能在视口外——连线指到首个可见行
    const t =
        targets.find((r) => r.bottom > 0 && r.top < window.innerHeight) ??
        targets[0]!;
    const x0 = from.x;
    const y0 = from.y;
    const x1 = t.left;
    const y1 = t.top + t.height / 2;
    const dx = x1 - x0;
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", "sa-arc-svg");
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute(
        "d",
        `M ${x0} ${y0} C ${x0 + dx * 0.4} ${y0}, ${x1 - dx * 0.4} ${y1}, ${x1} ${y1}`,
    );
    path.setAttribute("class", "sa-arc-path");
    path.setAttribute("pathLength", "1");
    svg.append(path);
    fxHost().append(svg);
    arcSvg = svg;
    armArcDismiss(svg, opts);
    landTimer = window.setTimeout(clearLandFx, ARC_TOTAL_MS);
}

/** 落句引导连线（DOM 元素版）——提取行级矩形并委托 landRects。 */
export function land(
    from: { x: number; y: number } | null,
    els: Element[],
    opts?: LandOptions,
): void {
    landRects(from, lineRects(els), opts);
}
