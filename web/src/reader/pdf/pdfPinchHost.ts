// pdfPinchHost —— PDF 双阶段捏合缩放控制器（自 PdfPane.tsx 拆出）。
// 预览期零布局重排，以 CSS transform + ::after 钉住滚动底板；提交期一次原子重排。

import { clamp } from "../logic/paneUtils";
import {
    attachPinchGesture,
    ZOOM_MAX,
    ZOOM_MIN,
    type PinchController,
} from "../logic/pinchZoom";
import type { PdfSession } from "./pdfSession";

interface PinchState {
    cr: DOMRect;
    Wc: number;
    Hc: number;
    sl0: number;
    st0: number;
    sw0: number;
    sh0: number;
    s0: number;
    curScale: number;
    anchorPage: number;
    px0: number;
    py0: number;
    fx: number;
    fy: number;
    Wmax0: number;
    Wa0: number;
    La0: number;
    gapsAbove: number;
    gapsBelow: number;
    panX: number;
    panY: number;
    targetX: number;
    targetY: number;
}

export interface PdfPinchHostDeps {
    session: PdfSession;
    stageEl: HTMLElement;
    containerEl: HTMLElement;
    viewerEl: HTMLElement;
    canSync(): boolean;
    applyScaleWith(nextZoom: string, afterScale: () => boolean | void): boolean;
    invalidateGeom(): void;
    markLayoutReady(): void;
    onBeforeStart(): void;
    onCommitZoom(nextZoom: string): void;
}

export function attachPdfPinchHost(deps: PdfPinchHostDeps): {
    abort(): void;
    dispose(): void;
} {
    const { session: s, stageEl, containerEl, viewerEl } = deps;
    let pinch: PinchState | null = null;
    let pinchRaf = 0;
    let pinchCtl: PinchController | null = null;

    const computePinchTransform = (p: PinchState) => {
        const r = p.curScale / p.s0;
        const rawUx = p.px0 * (1 - r) + p.panX;
        const rawUy = p.py0 * (1 - r) + p.panY;

        const maxSl = Math.max(0, r * p.Wmax0 - p.Wc);
        const La1 = Math.max(0, (p.Wc - r * p.Wa0) / 2);
        const curL = r * (p.La0 - p.sl0);
        const ux = clamp(rawUx, La1 - maxSl - curL, La1 - curL);

        const topVis = r * p.st0;
        const grow = Math.max(0, r - 1);
        const maxUy = topVis - grow * p.gapsAbove;
        const minUy = Math.min(
            maxUy,
            Math.min(0, p.Hc - r * p.sh0) + topVis + grow * p.gapsBelow,
        );
        const uy = clamp(rawUy, minUy, maxUy);

        p.targetX = p.cr.left + r * p.px0 + ux;
        p.targetY = p.cr.top + r * p.py0 + uy;
        return { r, ux, uy };
    };

    const abort = () => {
        if (pinchRaf) {
            window.cancelAnimationFrame(pinchRaf);
            pinchRaf = 0;
        }
        pinchCtl?.cancel();
        if (!pinch) return;
        pinch = null;
        containerEl.classList.remove("is-pinching");
        containerEl.style.removeProperty("--pinch-sw");
        containerEl.style.removeProperty("--pinch-sh");
        viewerEl.style.transform = "";
        viewerEl.style.transformOrigin = "";
    };

    pinchCtl = attachPinchGesture(stageEl, {
        onStart(x, y) {
            if (!deps.canSync()) return false;
            const s0 = Number(s.viewer.currentScale) || 0;
            if (!(s0 > 0)) return false;
            const hitPg = containerEl.ownerDocument
                .elementFromPoint?.(x, y)
                ?.closest<HTMLElement>("[data-page-number]");
            const hitNum =
                hitPg && containerEl.contains(hitPg)
                    ? Number(hitPg.getAttribute("data-page-number"))
                    : NaN;
            const anchorPage =
                Number.isFinite(hitNum) && hitNum >= 1
                    ? hitNum
                    : s.pageNumber();
            const pgEl = s.pageDiv(anchorPage);
            if (!pgEl) return false;
            const pr = pgEl.getBoundingClientRect();
            if (!(pr.width > 0) || !(pr.height > 0)) return false;
            deps.onBeforeStart();
            const cr = containerEl.getBoundingClientRect();
            const Wc = containerEl.clientWidth;
            const Hc = containerEl.clientHeight;
            const sl0 = containerEl.scrollLeft;
            const st0 = containerEl.scrollTop;
            const sw0 = containerEl.scrollWidth;
            const sh0 = containerEl.scrollHeight;
            let Wmax0 = 0;
            let pagesAbove = 0;
            let pagesBelow = 0;
            const views = s.pageViews();
            for (let i = 0; i < views.length; i++) {
                const d = views[i]?.div;
                if (!d) continue;
                if (d.offsetWidth > Wmax0) Wmax0 = d.offsetWidth;
                if (i < anchorPage - 1) pagesAbove += d.offsetHeight;
                else if (i > anchorPage - 1) pagesBelow += d.offsetHeight;
            }
            if (!(Wmax0 > 0)) Wmax0 = sw0 || pr.width;
            const gapsAbove = Math.max(0, pgEl.offsetTop - pagesAbove);
            const gapsBelow = Math.max(
                0,
                sh0 - pgEl.offsetTop - pgEl.offsetHeight - pagesBelow,
            );
            pinch = {
                cr,
                Wc,
                Hc,
                sl0,
                st0,
                sw0,
                sh0,
                s0,
                curScale: s0,
                anchorPage,
                px0: x - cr.left,
                py0: y - cr.top,
                fx: (x - pr.left) / pr.width,
                fy: (y - pr.top) / pr.height,
                Wmax0,
                Wa0: pr.width,
                La0: pr.left - cr.left + sl0,
                gapsAbove,
                gapsBelow,
                panX: 0,
                panY: 0,
                targetX: x,
                targetY: y,
            };
            containerEl.style.setProperty("--pinch-sw", `${sw0}px`);
            containerEl.style.setProperty("--pinch-sh", `${sh0}px`);
            containerEl.classList.add("is-pinching");
            viewerEl.style.transformOrigin = `${sl0}px ${st0}px`;
        },
        onChange(factor, _x, _y, dx, dy) {
            const p = pinch;
            if (!p) return;
            p.curScale = clamp(
                p.curScale * factor,
                Math.min(p.s0, ZOOM_MIN / 100),
                Math.max(p.s0, ZOOM_MAX / 100),
            );
            p.panX += dx;
            p.panY += dy;
            if (pinchRaf) return;
            pinchRaf = window.requestAnimationFrame(() => {
                pinchRaf = 0;
                if (!pinch) return;
                const { r, ux, uy } = computePinchTransform(pinch);
                viewerEl.style.transform = `translate3d(${ux}px, ${uy}px, 0) scale(${r})`;
            });
        },
        onEnd(cancelled) {
            const p = pinch;
            if (pinchRaf) {
                window.cancelAnimationFrame(pinchRaf);
                pinchRaf = 0;
            }
            const last =
                p && !cancelled ? computePinchTransform(p) : null;
            abort();
            if (cancelled || !p || !last || !deps.canSync()) return;
            if (Math.abs(p.curScale - p.s0) < 0.005) {
                containerEl.scrollLeft -= last.ux;
                containerEl.scrollTop -= last.uy;
                return;
            }
            const nextPct = clamp(
                Math.round(p.curScale * 100),
                ZOOM_MIN,
                ZOOM_MAX,
            );
            const curPct = Math.round(p.s0 * 100);
            if (nextPct === curPct) {
                containerEl.scrollLeft -= last.ux;
                containerEl.scrollTop -= last.uy;
                return;
            }
            const nextZoom = `${nextPct}%`;
            deps.applyScaleWith(nextZoom, () => {
                deps.invalidateGeom();
                const pgNow = s.pageDiv(p.anchorPage);
                if (pgNow) {
                    const rNow = pgNow.getBoundingClientRect();
                    containerEl.scrollLeft +=
                        rNow.left + p.fx * rNow.width - p.targetX;
                    containerEl.scrollTop +=
                        rNow.top + p.fy * rNow.height - p.targetY;
                }
                deps.markLayoutReady();
            });
            deps.onCommitZoom(nextZoom);
        },
    });

    return {
        abort,
        dispose() {
            abort();
            pinchCtl?.dispose();
            pinchCtl = null;
        },
    };
}
