// keymap + EscStack —— 阅读器唯一键盘分发器与统一 Esc 层栈。
// 合并原 chrome/keymap.ts + sel/escstack.ts，删除死键 t / sel:xlat。
// 所有浮层（editor > cite > find > menu > info > help > sel > sent）经此单一 EscStack
// 逐层塌陷，不再在卡片/面板/DocInfo/ContextMenu 里各自挂零散 Escape 监听。

import { collapseSelection, hasLiveSelection } from "./hitContext";

// ---------------------------------------------------------------- EscStack

export const ESC_ORDER = [
    "lightbox",
    "editor",
    "cite",
    "find",
    "menu",
    "info",
    "help",
    "sel",
    "sent",
] as const;
export type EscLayer = (typeof ESC_ORDER)[number];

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
    pdfjs?(): { armed?: boolean; selected?: boolean };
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
    if (he.closest?.("a[href^='#bib.'], a.cite-ref")) return "citeA";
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
            !!(t as Element | null)?.closest?.(
                "a[href^='#bib.'], a.cite-ref, .ltx_cite",
            ));
    const pdfjs = hooks.pdfjs ?? (() => ({ armed: false, selected: false }));

    const stack = opts.stack ?? new EscStack();
    if (!opts.stack) {
        stack.bind("editor", {
            isOpen: () => !!pdfjs().selected,
            passive: true,
        });
        for (const layer of ["cite", "find", "menu", "info", "help"] as const)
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
        const t0 = performance.now();
        const ctx = ctxName(e.target);
        const done = (action: string) =>
            hooks.act?.("dispatch", {
                key: e.key,
                ctx,
                action,
                ms: performance.now() - t0,
            });
        const pass = () =>
            hooks.act?.("dispatch", {
                key: e.key,
                ctx,
                action: "pass",
                ms: performance.now() - t0,
            });

        // 0. lightbox modal：仅放行 Esc 入统一 EscStack，拦截 Ctrl/Cmd+F 与 Tab 焦点逃逸
        if (stack.isOpen("lightbox") && e.key !== "Escape") {
            if (e.isComposing) {
                pass();
                return;
            }
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
                e.preventDefault();
            } else if (e.key === "Tab") {
                const dlg =
                    document.querySelector<HTMLElement>(".fig-lightbox");
                const focusables = dlg
                    ? [
                          ...dlg.querySelectorAll<HTMLElement>(
                              "button:not(:disabled), [tabindex]:not([tabindex='-1'])",
                          ),
                      ]
                    : [];
                if (focusables.length > 0) {
                    e.preventDefault();
                    const cur = focusables.indexOf(
                        document.activeElement as HTMLElement,
                    );
                    const next = e.shiftKey
                        ? cur <= 0
                            ? focusables.length - 1
                            : cur - 1
                        : cur < 0 || cur >= focusables.length - 1
                          ? 0
                          : cur + 1;
                    focusables[next]?.focus();
                } else {
                    e.preventDefault();
                }
            }
            e.stopImmediatePropagation();
            pass();
            return;
        }
        // 1. Ctrl/Cmd+F
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
            e.preventDefault();
            done("ui:find");
            return;
        }
        // 2. IME 组合期
        if (e.isComposing) {
            pass();
            return;
        }
        // 3. 输入控件（.findbar 内 Esc 放行入统一 EscStack，按 editor > cite > find 塌层）
        if (inInput(e.target) && !(e.key === "Escape" && inFindbar(e.target))) {
            pass();
            return;
        }
        // 4. Esc 层栈：一次恰好塌一层
        if (e.key === "Escape") {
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
            return;
        }
        // 6. help modal：'?' toggle 之外全灭 + sIP
        if (stack.isOpen("help")) {
            if (e.key === "?") {
                done("ui:help");
                return;
            }
            e.stopImmediatePropagation();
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
        // 10. pdf.js 编辑器选中态占有 Backspace/Delete
        if (pdfjs().selected && (e.key === "Backspace" || e.key === "Delete")) {
            done("pdfjs:own");
            return;
        }
        // 11. 快捷键映射表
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
