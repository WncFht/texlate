/**
 * 引用反查（Find Usages）交互控制器：负责悬停/轻触/右键/命令打开悬浮卡片与目标高亮。
 * 索引构建与语境句抽取位于 ./usagesIndex。
 */

import {
    attachHoverCard,
    cardPlacement,
    clampRectToViewport,
    type CardPlacement,
    type HoverCardCtl,
} from "../cards/PopoverCard";
import { fillPairZh, type UsageEntry, type UsageIndex } from "./usagesIndex";

export { cardPlacement, type CardPlacement };
export * from "./usagesIndex";

export interface UsagesPaneLike {
    el: HTMLElement;
    bodyEl(): HTMLElement;
}

export interface UsagesSource {
    forEl(el: Element | null): UsageEntry | undefined;
    forId(id: string): UsageEntry | undefined;
}

export interface UsagesOpen {
    rect: { left: number; right: number; top: number; bottom: number };
    entry: UsageEntry;
    trigger: HTMLElement;
    via: "hover" | "tap" | "contextmenu" | "focus" | "command";
}

export interface UsagesDeps {
    source(): UsagesSource | undefined;
    open(p: UsagesOpen): void;
    close(): void;
    onWillOpen?(): void;
    pairIndex?(): UsageIndex | undefined;
}

export interface UsagesCtl {
    openFor(target: Element | string | null, anchor?: Element | null): boolean;
    close(refocus?: boolean): void;
    cardEnter(): void;
    cardLeave(): void;
    isOpen(): boolean;
    armTargets(root: HTMLElement): void;
    dispose(): void;
}

const HOVERABLE = new Set<UsageEntry["target"]["kind"]>([
    "figure",
    "table",
    "bib",
]);
const TAPABLE = new Set<UsageEntry["target"]["kind"]>([
    "figure",
    "table",
    "bib",
    "equation",
    "theorem",
]);

const onAnchor = (t: EventTarget | null): boolean =>
    (t as Element | null)?.closest?.("a") != null ||
    (t as Element | null)?.closest?.(".cite-ref, .ltx_cite") != null;

const anchorRect = (host: HTMLElement) => {
    const cap = host.querySelector("figcaption");
    return clampRectToViewport((cap ?? host).getBoundingClientRect());
};

export function attachUsages(
    pane: UsagesPaneLike,
    deps: UsagesDeps,
): UsagesCtl {
    let cardOpen = false;
    let hoverCtl: HoverCardCtl | null = null;

    const fire = (
        entry: UsageEntry,
        trigger: HTMLElement,
        rect: UsagesOpen["rect"],
        via: UsagesOpen["via"],
    ) => {
        deps.onWillOpen?.();
        hoverCtl?.markOpened(trigger, entry.target.el ?? trigger);
        cardOpen = true;
        fillPairZh(entry, deps.pairIndex?.());
        deps.open({ rect, entry, trigger, via });
    };

    hoverCtl = attachHoverCard<UsageEntry>({
        surfaceEl: pane.bodyEl(),
        hostEl: pane.el,
        cardSel: ".usage-card",
        focusableInCardSel: ".usage-card button, .usage-card a[href]",
        isOpen: () => cardOpen,
        handleContextMenu: true,
        resolve(target, via, isTouch) {
            if (onAnchor(target)) return null;
            const entry = deps.source()?.forEl(target as Element | null);
            const host = entry?.target.el ?? null;
            if (!entry || !host) return null;
            if (via === "contextmenu") return { key: host, payload: entry };
            if (via === "tap" && isTouch) {
                return TAPABLE.has(entry.target.kind)
                    ? { key: host, payload: entry }
                    : null;
            }
            return HOVERABLE.has(entry.target.kind)
                ? { key: host, payload: entry }
                : null;
        },
        onOpen(entry, trigger, via) {
            fire(
                entry,
                trigger as HTMLElement,
                anchorRect(entry.target.el),
                via,
            );
        },
        onClose() {
            if (!cardOpen) return;
            cardOpen = false;
            deps.close();
        },
        onClick(e, _isTouch, hit) {
            if (onAnchor(e.target)) {
                if (cardOpen) hoverCtl?.close(false);
                return true;
            }
            if (!hit) {
                if (cardOpen) hoverCtl?.close(false);
                return true;
            }
            fire(
                hit.payload,
                hit.key as HTMLElement,
                anchorRect(hit.payload.target.el),
                "tap",
            );
            return true;
        },
    });

    return {
        openFor(target, anchor) {
            const src = deps.source();
            if (!src) return false;
            const entry =
                typeof target === "string"
                    ? src.forId(target)
                    : src.forEl(target);
            if (!entry) return false;
            const host = entry.target.el;
            const a = anchor as HTMLElement | null;
            const rect = a?.isConnected
                ? clampRectToViewport(
                      a.getClientRects()[0] ?? a.getBoundingClientRect(),
                  )
                : host?.isConnected
                  ? anchorRect(host)
                  : null;
            if (!rect) return false;
            fire(entry, a?.isConnected ? a : (host ?? a)!, rect, "command");
            return true;
        },
        close: (refocus) => hoverCtl?.close(refocus),
        cardEnter: () => hoverCtl?.cardEnter(),
        cardLeave: () => hoverCtl?.cardLeave(),
        isOpen: () => cardOpen,
        armTargets(root) {
            for (const el of root.querySelectorAll<HTMLElement>(
                "figure, .ltx_bibitem",
            ))
                if (el.tabIndex < 0) el.tabIndex = 0;
            const src = deps.source() as { entries?: UsageEntry[] } | undefined;
            for (const e of src?.entries ?? []) {
                const el = e.target.el;
                if (el && root.contains(el)) el.classList.add("insp-t");
            }
        },
        dispose: () => hoverCtl?.dispose(),
    };
}
