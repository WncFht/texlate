// useChunkPaneHost —— 合并 DomPane 与 HtmlPane 共享的滚动/缩放/几何/闪记/引用宿主骨架。
// 只做组合式 Hook，不做 OOP 继承。

import { createEffect, onCleanup, onMount, untrack } from "solid-js";
import type { DocId, Pos } from "../logic/alignment";
import { unlinkSelfArxiv } from "../logic/arxivLinkify";
import { zoomToFontPx } from "../logic/paneUtils";
import {
    bindChunkGeom,
    makeChunkPaneHandle,
    onPaneScroll,
    type ChunkPaneHandle,
} from "../logic/sync";

export interface UseChunkPaneHostOpts {
    kind: "dom" | "html";
    side(): DocId;
    zoom(): string | undefined;
    currentArxivId(): string | null | undefined;
    isReady(): boolean;
    onScroll?(): void;
}

export function useChunkPaneHost(opts: UseChunkPaneHostOpts) {
    let scrollEl: HTMLDivElement | null = null;
    let bodyEl: HTMLDivElement | null = null;
    let flashEl: HTMLElement | null = null;
    let flashTimer = 0;

    const geom = bindChunkGeom(
        () => scrollEl,
        () => bodyEl,
    );

    const baseHandle: ChunkPaneHandle = makeChunkPaneHandle({
        kind: opts.kind,
        side: untrack(opts.side),
        scroller: () => scrollEl,
        body: () => bodyEl,
        geom,
    });

    const extendHandle = <H extends ChunkPaneHandle>(
        extra: Omit<H, Exclude<keyof ChunkPaneHandle, "kind" | "gotoAnchor">>,
    ): H => {
        const out = {} as H;
        Object.defineProperties(
            out,
            Object.getOwnPropertyDescriptors(baseHandle),
        );
        Object.defineProperties(out, Object.getOwnPropertyDescriptors(extra));
        return out;
    };

    const flash = (el: HTMLElement) => {
        if (flashEl && flashEl !== el) flashEl.classList.remove("cite-flash");
        window.clearTimeout(flashTimer);
        flashEl = el;
        el.classList.add("cite-flash");
        flashTimer = window.setTimeout(() => {
            el.classList.remove("cite-flash");
            if (flashEl === el) flashEl = null;
        }, 1400);
    };

    const scrollToEl = (el: HTMLElement, offsetPx = 12) => {
        if (!scrollEl) return;
        const sr = scrollEl.getBoundingClientRect();
        scrollEl.scrollTop +=
            el.getBoundingClientRect().top - sr.top - offsetPx;
    };

    onMount(() => {
        if (scrollEl) {
            onPaneScroll(scrollEl, () => opts.onScroll?.());
        }
    });

    createEffect(() => {
        const z = opts.zoom();
        if (z && bodyEl) {
            bodyEl.style.fontSize = `${zoomToFontPx(z)}px`;
            geom.invalidate();
        }
    });

    createEffect(() => {
        const id = opts.currentArxivId();
        if (!opts.isReady() || !id || !bodyEl) return;
        unlinkSelfArxiv(bodyEl, id);
    });

    const capturePair = (fn: () => void): { pre: Pos; post: Pos } => {
        const pre = baseHandle.capture();
        fn();
        return { pre, post: baseHandle.capture() };
    };

    const detach = () => {
        scrollEl = null;
        bodyEl = null;
    };

    onCleanup(() => {
        window.clearTimeout(flashTimer);
        flashEl?.classList.remove("cite-flash");
        flashEl = null;
        geom.dispose();
    });

    return {
        get scrollEl() {
            return scrollEl;
        },
        setScrollEl: (el: HTMLDivElement) => {
            scrollEl = el;
        },
        get bodyEl() {
            return bodyEl;
        },
        setBodyEl: (el: HTMLDivElement) => {
            bodyEl = el;
        },
        geom,
        baseHandle,
        extendHandle,
        detach,
        flash,
        scrollToEl,
        capturePair,
    };
}
