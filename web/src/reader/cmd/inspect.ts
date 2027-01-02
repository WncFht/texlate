/**
 * ⌘/Ctrl 检视层：按住修饰键时高亮跨栏锚点与引用目标，支持 Alt+Click 跳转对栏与点击打开卡片。
 */

import { other, type DocId } from "../logic/alignment";
import { MATH_SEL } from "./hitContext";

const ANCHOR_SEL =
    "a[href^='#'], .cite-ref, [data-bib-key], section.linkAnnotation a";
const CARD_CHROME_SEL =
    ".reader-pop, button, input, textarea, select, [contenteditable='true']";
const EXT_LINK_SEL = "a[href^='http']";
const TITLE_SEL = ".ltx_title, h1, h2, h3, h4, h5, h6";

const ACCEL_IS_MAC = (() => {
    const nav = navigator as Navigator & {
        userAgentData?: { platform?: string };
    };
    const plat = nav.userAgentData?.platform ?? nav.platform ?? "";
    return /mac/i.test(plat);
})();

const isAccel = (e: MouseEvent | KeyboardEvent) =>
    ACCEL_IS_MAC ? e.metaKey : e.ctrlKey;

const normSide = (v: string | null | undefined): DocId | null =>
    v === "original" || v === "translated" ? v : null;

export interface InspectHandle {
    readonly el: HTMLElement | null;
    readonly bodyEl?: HTMLElement | null;
    usageIndex?():
        | {
              forEl(
                  el: Element | null,
              ):
                  | { target: { el?: HTMLElement | null; kind: string } }
                  | undefined;
          }
        | undefined;
    destAtPoint?(x: number, y: number, tol?: number): string | null;
    destHotAt?(
        x: number,
        y: number,
    ): { dest: string; els: HTMLElement[] } | null;
    inspectAt?(x: number, y: number): boolean;
    inspectDestAt?(x: number, y: number): { dest: unknown } | null;
    armInspect?(): void;
}

export interface InspectDeps {
    rootEl(): HTMLElement | undefined;
    handleOf(side: DocId): InspectHandle | undefined;
    pdfjsArmed?(side: DocId): boolean;
    anyPdfjsArmed?(): boolean;
    hasLiveSelection?(): boolean;
    mirror(dst: DocId, dest: unknown): void;
    openMathAt?(
        el: Element | null,
        side: DocId,
        clientX: number,
        clientY: number,
    ): boolean;
    hoverMathAt?(
        el: Element | null,
        side: DocId | null,
        clientX: number,
        clientY: number,
    ): boolean;
    clearMathHover?(): void;
    enabled?(): boolean;
}

export function attachInspect(deps: InspectDeps): {
    disarm(): void;
    dispose(): void;
} {
    let armed = false;
    let lastX = 0;
    let lastY = 0;
    let hotEls: Element[] = [];
    let curEl: HTMLElement | null = null;
    let moveTimer = 0;
    let pend: { x: number; y: number } | null = null;

    const clearFx = () => {
        for (const e of hotEls) e.classList.remove("insp-hot");
        hotEls = [];
        if (curEl) {
            curEl.style.cursor = "";
            curEl = null;
        }
        deps.clearMathHover?.();
    };

    const isTitleHit = (host: Element, el: Element | null) => {
        const titleEl = el?.closest?.(TITLE_SEL);
        return titleEl != null && host.contains(titleEl);
    };

    const hoverEval = (x: number, y: number) => {
        let hots: Element[] = [];
        let cur: HTMLElement | null = null;
        let mathHovered = false;
        const el = document.elementFromPoint?.(x, y) ?? null;
        const side = normSide(
            el?.closest?.(".pane")?.getAttribute("data-side"),
        );
        const h = side ? deps.handleOf(side) : undefined;
        if (h && side && !deps.pdfjsArmed?.(side)) {
            const body = h.bodyEl ?? null;
            if (body) {
                if (el && body.contains(el)) {
                    const a = el.closest(ANCHOR_SEL);
                    if (a && body.contains(a)) {
                        hots = [a];
                    } else {
                        const mathEl = el.closest(MATH_SEL);
                        if (mathEl && body.contains(mathEl)) {
                            hots = [mathEl];
                            cur = h.el;
                        } else {
                            const entry = h.usageIndex?.()?.forEl(el);
                            const host = entry?.target.el;
                            if (
                                entry &&
                                host &&
                                (entry.target.kind !== "section" ||
                                    isTitleHit(host, el))
                            ) {
                                hots = [host];
                            }
                        }
                    }
                }
            } else {
                const a = el?.closest?.("section.linkAnnotation a");
                if (a) {
                    hots = [a];
                } else if (el?.closest?.("[data-page-number]")) {
                    const hit = h.destHotAt?.(x, y);
                    if (hit) {
                        cur = h.el;
                        hots = hit.els;
                    } else if (deps.hoverMathAt?.(el, side, x, y)) {
                        cur = h.el;
                        mathHovered = true;
                    }
                }
            }
        }
        if (!mathHovered) deps.clearMathHover?.();
        if (hots.length !== hotEls.length || hots[0] !== hotEls[0]) {
            for (const e of hotEls) e.classList.remove("insp-hot");
            for (const e of hots) e.classList.add("insp-hot");
            hotEls = hots;
        }
        if (cur !== curEl) {
            if (curEl) curEl.style.cursor = "";
            if (cur) cur.style.cursor = "pointer";
            curEl = cur;
        }
    };

    const setArmed = (v: boolean) => {
        if (v === armed) return;
        armed = v;
        const root = deps.rootEl();
        const reveal = v && !(deps.anyPdfjsArmed?.() ?? false);
        root?.classList.toggle("insp-armed", reveal);
        if (v) {
            for (const s of ["original", "translated"] as const) {
                deps.handleOf(s)?.armInspect?.();
            }
            hoverEval(lastX, lastY);
        } else {
            if (moveTimer) {
                window.clearTimeout(moveTimer);
                moveTimer = 0;
            }
            pend = null;
            clearFx();
        }
    };

    const onInspKey = (e: KeyboardEvent) => {
        if (deps.enabled?.() === false) {
            setArmed(false);
            return;
        }
        const a = isAccel(e);
        if (a !== armed) setArmed(a);
    };
    const onInspMove = (e: PointerEvent) => {
        lastX = e.clientX;
        lastY = e.clientY;
        if (deps.enabled?.() === false) {
            setArmed(false);
            return;
        }
        if (!armed) return;
        if (moveTimer) {
            pend = { x: e.clientX, y: e.clientY };
            return;
        }
        hoverEval(e.clientX, e.clientY);
        moveTimer = window.setTimeout(() => {
            moveTimer = 0;
            const p = pend;
            pend = null;
            if (p && armed) hoverEval(p.x, p.y);
        }, 60);
    };
    const onInspBlur = () => setArmed(false);
    const onInspVis = () => {
        if (document.visibilityState !== "visible") setArmed(false);
    };
    const onInspClick = (e: MouseEvent) => {
        if (deps.enabled?.() === false) {
            setArmed(false);
            return;
        }
        if (!isAccel(e) || e.detail === 0 || e.shiftKey) return;
        const target = e.target as Element | null;
        if (!target?.closest) return;
        if (target.closest(CARD_CHROME_SEL) || target.closest(EXT_LINK_SEL))
            return;
        if (deps.hasLiveSelection?.()) return;
        const side = normSide(
            target.closest(".pane")?.getAttribute("data-side"),
        );
        if (!side) return;
        const h = deps.handleOf(side);
        if (!h || deps.pdfjsArmed?.(side)) return;
        const swallow = () => {
            e.preventDefault();
            e.stopPropagation();
        };
        const onMath = target.closest(MATH_SEL) != null;
        const inSurface = () => {
            const body = h.bodyEl ?? null;
            if (body) return body.contains(target);
            return (
                !!h.el?.contains(target) &&
                target.closest("[data-page-number]") != null
            );
        };
        if (e.altKey) {
            const r = h.inspectDestAt?.(e.clientX, e.clientY) ?? null;
            if (r?.dest != null) {
                swallow();
                deps.mirror(other(side), r.dest);
                return;
            }
            if (onMath) return;
            if (inSurface()) swallow();
            return;
        }
        if (h.inspectAt?.(e.clientX, e.clientY)) {
            swallow();
            return;
        }
        if (deps.openMathAt?.(target, side, e.clientX, e.clientY)) {
            swallow();
            return;
        }
        if (onMath) return;
        if (inSurface()) swallow();
    };

    document.addEventListener("keydown", onInspKey, true);
    document.addEventListener("keyup", onInspKey, true);
    document.addEventListener("pointermove", onInspMove, true);
    document.addEventListener("click", onInspClick, true);
    window.addEventListener("blur", onInspBlur);
    document.addEventListener("visibilitychange", onInspVis);

    return {
        disarm() {
            setArmed(false);
        },
        dispose() {
            document.removeEventListener("keydown", onInspKey, true);
            document.removeEventListener("keyup", onInspKey, true);
            document.removeEventListener("pointermove", onInspMove, true);
            document.removeEventListener("click", onInspClick, true);
            window.removeEventListener("blur", onInspBlur);
            document.removeEventListener("visibilitychange", onInspVis);
            setArmed(false);
            deps.rootEl()?.classList.remove("insp-armed");
            clearFx();
        },
    };
}
