// keymap + EscStack + LAYER_SPEC —— 阅读器唯一图层策略源、键盘分发器与统一 Esc 层栈。
// 全部浮层层级顺序（lightbox > help > refs > card > find > sidebar > sel > sent）
// 与抑制通道、模态焦点域、Esc 塌层策略由此单一声明驱动。

import { collapseSelection, hasLiveSelection } from "./hitContext";

// ---------------------------------------------------------------- LAYER_SPEC

export type OverlayChannel = "floatbar" | "cursor" | "inspect";

export const ESC_ORDER = [
    "lightbox",
    "help",
    "refs",
    "card",
    "find",
    "sidebar",
    "sel",
    "sent",
] as const;
export type EscLayer = (typeof ESC_ORDER)[number];

export const OVERLAY_SURFACE_SEL =
    ".reader-pop, .refs-panel, .refs-backdrop, .kbd-help, .fig-lightbox, .share-pop, .stats-pop, .findbar, .pane-side, .tb-menu, .floatbar, dialog[open]";

export interface LayerShortcutCtx {
    activeEl: Element | null;
    cardKind?: string;
}

export interface LayerSpec {
    readonly id: EscLayer;
    readonly modal: boolean;
    readonly escFromOwnInput: string | false;
    readonly blocksShortcuts: boolean | ((ctx: LayerShortcutCtx) => boolean);
    readonly blocksFind: boolean;
    readonly suppresses: readonly OverlayChannel[];
}

const MODAL_CARD_KINDS = new Set(["share", "stats", "latex"]);

export const LAYER_SPEC: readonly LayerSpec[] = [
    {
        id: "lightbox",
        modal: true,
        escFromOwnInput: false,
        blocksShortcuts: true,
        blocksFind: true,
        suppresses: ["floatbar", "cursor", "inspect"],
    },
    {
        id: "help",
        modal: true,
        escFromOwnInput: false,
        blocksShortcuts: true,
        blocksFind: true,
        suppresses: ["floatbar", "cursor", "inspect"],
    },
    {
        id: "refs",
        modal: true,
        escFromOwnInput: ".refs-panel",
        blocksShortcuts: true,
        blocksFind: true,
        suppresses: ["floatbar", "cursor", "inspect"],
    },
    {
        id: "card",
        modal: false,
        escFromOwnInput: ".reader-pop",
        blocksShortcuts: ({ activeEl, cardKind }) =>
            (cardKind != null && MODAL_CARD_KINDS.has(cardKind)) ||
            !!activeEl?.closest?.(".reader-pop"),
        blocksFind: false,
        suppresses: ["floatbar", "cursor", "inspect"],
    },
    {
        id: "find",
        modal: false,
        escFromOwnInput: ".findbar",
        blocksShortcuts: false,
        blocksFind: false,
        suppresses: ["cursor"],
    },
    {
        id: "sidebar",
        modal: false,
        escFromOwnInput: false,
        blocksShortcuts: false,
        blocksFind: false,
        suppresses: ["cursor"],
    },
    {
        id: "sel",
        modal: false,
        escFromOwnInput: false,
        blocksShortcuts: false,
        blocksFind: false,
        suppresses: [],
    },
    {
        id: "sent",
        modal: false,
        escFromOwnInput: false,
        blocksShortcuts: false,
        blocksFind: false,
        suppresses: [],
    },
];

// ---------------------------------------------------------------- EscStack

export interface EscHandler {
    isOpen?(): boolean;
    close?(): void;
    passive?: boolean;
}

interface Entry extends EscHandler {
    flag?: { open: boolean };
}

export interface EscCollapse {
    layer: EscLayer;
    consumed: boolean;
}

export class EscStack {
    private entries = new Map<EscLayer, Entry>();

    push(layer: EscLayer, h: Omit<EscHandler, "isOpen"> = {}): () => void {
        const flag = { open: true };
        this.entries.set(layer, {
            ...h,
            flag,
            isOpen: () => flag.open,
        });
        return () => this.pop(layer);
    }

    bind(layer: EscLayer, h: EscHandler): () => void {
        this.entries.set(layer, h);
        return () => this.pop(layer);
    }

    pop(layer: EscLayer): boolean {
        return this.entries.delete(layer);
    }

    isOpen(layer: EscLayer): boolean {
        const en = this.entries.get(layer);
        return !!en && (en.isOpen?.() ?? false);
    }

    top(): EscLayer | null {
        for (const layer of ESC_ORDER) if (this.isOpen(layer)) return layer;
        return null;
    }

    openLayers(): EscLayer[] {
        return ESC_ORDER.filter((l) => this.isOpen(l));
    }

    collapseTop(): EscCollapse | null {
        for (const layer of ESC_ORDER) {
            const en = this.entries.get(layer);
            if (!en) continue;
            if (!(en.isOpen?.() ?? false)) continue;
            if (en.passive) return { layer, consumed: false };
            if (en.flag) en.flag.open = false;
            en.close?.();
            return { layer, consumed: true };
        }
        return null;
    }
}

// ---------------------------------------------------------------- Keymap

const INPUT_RE = /^(INPUT|TEXTAREA|SELECT)$/;
const REPEAT_OK = new Set(["[", "]"]);
const CITE_SEL = "a[href^='#bib.'], a[href^='#cite.'], a.cite-ref, .ltx_cite";

const inInput = (t: EventTarget | null): boolean => {
    const el = t as Element | null;
    return (
        !!el &&
        (INPUT_RE.test(el.tagName) ||
            (el as HTMLElement).isContentEditable === true)
    );
};

export interface KeymapHooks {
    act?(kind: string, detail?: unknown): void;
    isOpen?(layer: string): boolean;
    close?(layer: string): void;
    inFindbar?(target: EventTarget | null): boolean;
    hasSelection?(): boolean;
    onCite?(target: EventTarget | null): boolean;
    canFind?(): boolean;
    cardKind?(): string | undefined;
    timing?(ms: number): void;
}

export interface KeymapOpts {
    doc?: Document;
    stack?: EscStack;
}

export interface ReaderKeys {
    onKey(e: KeyboardEvent): void;
    stack: EscStack;
    dispose(): void;
}

export function ctxName(t: EventTarget | null): string {
    const el = t as Element | null;
    if (!el || el.nodeType !== 1) return "body";
    const doc = el.ownerDocument;
    if (el === doc?.body || el === doc?.documentElement) return "body";
    const he = el as HTMLElement;
    if (he.closest?.(".findbar"))
        return (he as HTMLInputElement).type === "checkbox"
            ? "fbCheck"
            : he.tagName === "INPUT"
              ? "fbInput"
              : "fbBtn";
    if (he.closest?.(".reader-pop")) return "cardBtn";
    if (he.closest?.(".kbd-help, .help-ov")) return "helpOv";
    if (he.isContentEditable) return "ce";
    if (he.tagName === "TEXTAREA") return "ta";
    if (he.tagName === "SELECT") return "sel";
    if (he.tagName === "INPUT") return "input";
    if (he.closest?.("a[href^='#bib.'], a[href^='#cite.'], a.cite-ref"))
        return "citeA";
    if (he.tagName === "A") return "link";
    if (he.tagName === "BUTTON") return "btn";
    if (he.closest?.(".pane")) return "viewer";
    return he.className ? String(he.className).split(" ")[0]! : he.tagName;
}

export function attachReaderKeys(
    hooks: KeymapHooks = {},
    opts: KeymapOpts = {},
): ReaderKeys {
    const doc = opts.doc ?? document;
    const inFindbar =
        hooks.inFindbar ??
        ((t: EventTarget | null) =>
            !!(t as Element | null)?.closest?.(".findbar"));
    const hasSelection = hooks.hasSelection ?? (() => hasLiveSelection(doc));
    const onCite =
        hooks.onCite ??
        ((t: EventTarget | null) =>
            !!(t as Element | null)?.closest?.(CITE_SEL));
    const stack = opts.stack ?? new EscStack();
    if (!opts.stack) {
        for (const layer of [
            "lightbox",
            "help",
            "refs",
            "card",
            "find",
            "sidebar",
        ] as const)
            stack.bind(layer, {
                isOpen: () => hooks.isOpen?.(layer) ?? false,
                close: () => hooks.close?.(layer),
            });
        stack.bind("sel", {
            isOpen: () => hasSelection(),
            close: () => {
                if (hooks.close) hooks.close("sel");
                else collapseSelection(doc);
            },
        });
    }

    const onKey = (e: KeyboardEvent): void => {
        const dbg = !!hooks.act;
        const t0 = dbg ? performance.now() : 0;
        const ctx = dbg ? ctxName(e.target) : "";
        const done = (action: string) => {
            if (!dbg) return;
            hooks.act!("dispatch", {
                key: e.key,
                ctx,
                action,
                ms: performance.now() - t0,
            });
        };
        const pass = () => {
            if (!dbg) return;
            hooks.act!("dispatch", {
                key: e.key,
                ctx,
                action: "pass",
                ms: performance.now() - t0,
            });
        };

        // 0. 原生 <dialog open> 独占键盘
        if (doc.querySelector("dialog[open]")) {
            pass();
            return;
        }
        // 1. IME 组合期
        if (e.isComposing) {
            pass();
            return;
        }

        const collapseEsc = () => {
            const col = stack.collapseTop();
            if (!col) {
                pass();
                return;
            }
            if (!col.consumed) {
                done(`esc:${col.layer}`);
                return;
            }
            e.preventDefault();
            e.stopImmediatePropagation();
            done(`esc:${col.layer}`);
        };

        // 2. 强模态层（lightbox > help > refs）统一收口
        const topModal = LAYER_SPEC.find((s) => s.modal && stack.isOpen(s.id));
        if (topModal) {
            if (e.key === "Escape") {
                const allowFromInput =
                    !inInput(e.target) ||
                    (topModal.escFromOwnInput !== false &&
                        e.target instanceof Element &&
                        !!e.target.closest(topModal.escFromOwnInput));
                if (!allowFromInput) {
                    pass();
                    return;
                }
                collapseEsc();
                return;
            }
            if (
                topModal.id === "help" &&
                e.key === "?" &&
                !e.ctrlKey &&
                !e.metaKey &&
                !e.altKey
            ) {
                done("ui:help");
                return;
            }
            if (
                topModal.blocksFind &&
                (e.ctrlKey || e.metaKey) &&
                e.key.toLowerCase() === "f"
            ) {
                e.preventDefault();
            }
            e.stopImmediatePropagation();
            pass();
            return;
        }

        // 3. Ctrl/Cmd+F（导读模式等 !canFind() 时保留浏览器原生查找）
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
            if (hooks.canFind && !hooks.canFind()) {
                pass();
                return;
            }
            e.preventDefault();
            done("ui:find");
            return;
        }

        // 4. 输入控件：仅放行当前打开层允许从自身输入控件塌层的 Escape
        const escFromInput =
            e.key === "Escape" &&
            (inFindbar(e.target) ||
                LAYER_SPEC.some(
                    (s) =>
                        stack.isOpen(s.id) &&
                        s.escFromOwnInput !== false &&
                        e.target instanceof Element &&
                        !!e.target.closest(s.escFromOwnInput),
                ));
        if (inInput(e.target) && !escFromInput) {
            pass();
            return;
        }

        // 5. Esc 层栈：一次恰好塌一层
        if (e.key === "Escape") {
            collapseEsc();
            return;
        }

        // 6. 活动层 blocksShortcuts 或打开的 .tb-menu 阻断阅读器快捷键
        if (doc.querySelector(".tb-menu")) {
            pass();
            return;
        }
        const shortcutCtx: LayerShortcutCtx = {
            activeEl: doc.activeElement,
            cardKind: hooks.cardKind?.(),
        };
        const blocked = LAYER_SPEC.some(
            (s) =>
                stack.isOpen(s.id) &&
                (typeof s.blocksShortcuts === "function"
                    ? s.blocksShortcuts(shortcutCtx)
                    : s.blocksShortcuts),
        );
        if (blocked) {
            pass();
            return;
        }
        // .findbar 内部按钮按 Backspace 不误触发 nav:back
        if (e.key === "Backspace" && inFindbar(e.target)) {
            pass();
            return;
        }

        // 7. Alt+←→
        if (e.altKey && !e.ctrlKey && !e.metaKey) {
            if (e.key === "ArrowLeft") {
                e.preventDefault();
                done("nav:back");
                return;
            }
            if (e.key === "ArrowRight") {
                e.preventDefault();
                done("nav:fwd");
                return;
            }
            pass();
            return;
        }
        // 8. 其余修饰键全放
        if (e.ctrlKey || e.metaKey || e.altKey) {
            pass();
            return;
        }
        // 9. 连发策略
        if (e.repeat && !REPEAT_OK.has(e.key)) {
            pass();
            return;
        }
        // 10. 快捷键映射表
        switch (e.key) {
            case "l":
            case "L":
                done(hasSelection() ? "sel:lookup" : "noop:sel");
                return;
            case "c":
            case "C":
                if (hasSelection()) {
                    done("sel:copy");
                    return;
                }
                if (onCite(e.target)) {
                    done("cite:open");
                    return;
                }
                done("noop:sel");
                return;
            case "s":
            case "S":
                done("ui:sync");
                return;
            case "1":
            case "2":
            case "3":
            case "4":
                done(`mode:${e.key}`);
                return;
            case "[":
                done("page:-1");
                return;
            case "]":
                done("page:+1");
                return;
            case "+":
            case "=":
                done("zoom:+");
                return;
            case "-":
            case "_":
                done("zoom:-");
                return;
            case "0":
                done("zoom:reset");
                return;
            case "?":
                done("ui:help");
                return;
            case "/":
                if (hooks.canFind && !hooks.canFind()) {
                    pass();
                    return;
                }
                e.preventDefault();
                done("ui:find");
                return;
            case "Backspace":
                e.preventDefault();
                done("nav:back");
                return;
            default:
                pass();
        }
    };

    doc.addEventListener("keydown", onKey);
    return {
        onKey,
        stack,
        dispose: () => doc.removeEventListener("keydown", onKey),
    };
}
