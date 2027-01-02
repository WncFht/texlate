// @vitest-environment jsdom
// Track B 直接交互回归测试：
// - arxivHoverCtl 左键弹卡 + 点空白关 + ⌘/Ctrl+Click & 中键 & 非折叠选区放行
// - FloatBar 固定顺序 + chunk.retx 单段显/多段隐 + sel.arxiv 互斥
// - DOM/HTML 行内公式普通点击/拖拽不误弹、Alt+Click 直复制、展示公式点击开卡
// - 展示公式悬停淡框 + .math-tex-btn 直复制闪「已复制」1.2s + approx/缺失回退开 LatexCard
// - PDF d=1 展示公式：alignController 让位、math 槽位渲染与清槽
// - LatexCard 同步/异步自动聚焦 .latex-copy；CiteCardBody 复制按钮；attachInspect openMathAt

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, createSignal } from "solid-js";
import { render } from "solid-js/web";

import { createReaderStore } from "../reader/state/readerStore";
import { createNavController } from "../reader/state/navController";
import { createCommandBus } from "../reader/state/commandBus";
import { createOverlayHost } from "../reader/state/overlayHost";
import {
    createCopyLatexHost,
    type LatexCardState,
} from "../reader/state/copyLatexHost";
import { createPdfAlignBinding } from "../reader/state/alignController";
import {
    Registry,
    registerCommands,
    type CmdCtx,
} from "../reader/cmd/commands";
import { attachInspect } from "../reader/cmd/inspect";
import {
    buildSentMapIndex,
    createPdfSentOverlay,
    type PdfOverlayEventBus,
} from "../reader/pdf/pdfSentOverlay";
import LatexCard from "../reader/cards/LatexCard";
import { CiteCardBody } from "../reader/cards/CiteCard";
import { HOVER_OPEN_DELAY, PopoverCard } from "../reader/cards/PopoverCard";
import { toast } from "../stores/toastStore";
import { taskStore } from "../stores/tasks";
import { t } from "../i18n";
import { snap } from "./fakes";

const IS_MAC = /mac/i.test(
    (navigator as Navigator & { userAgentData?: { platform?: string } })
        .userAgentData?.platform ??
        navigator.platform ??
        "",
);
const ACCEL = IS_MAC ? { metaKey: true } : { ctrlKey: true };

const makePointerEvent = (
    type: string,
    init: MouseEventInit & { pointerType?: string; buttons?: number } = {},
) => {
    const { pointerType = "mouse", buttons = 0, ...rest } = init;
    const ev = new MouseEvent(type, {
        bubbles: true,
        cancelable: true,
        ...rest,
    });
    Object.defineProperty(ev, "pointerType", { value: pointerType });
    Object.defineProperty(ev, "buttons", { value: buttons });
    return ev;
};

const makeBus = (): PdfOverlayEventBus => {
    const map = new Map<string, Set<(e: { pageNumber?: number }) => void>>();
    return {
        on(ev, fn) {
            let s = map.get(ev);
            if (!s) {
                s = new Set();
                map.set(ev, s);
            }
            s.add(fn);
        },
        off(ev, fn) {
            map.get(ev)?.delete(fn);
        },
    };
};

let cleanup: (() => void) | undefined;

beforeEach(() => {
    document.body.innerHTML = "";
    toast.clear();
    Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
});

afterEach(() => {
    cleanup?.();
    cleanup = undefined;
    document.body.innerHTML = "";
    toast.clear();
    vi.restoreAllMocks();
    vi.useRealTimers();
});

describe("Track B: arxivHoverCtl 左键弹卡 + 空白关 + 修饰键放行", () => {
    it("普通左键开卡、点空白关、⌘/Ctrl+Click 与中键放行原生跳转、非折叠选区不弹卡", () => {
        const pane = document.createElement("div");
        pane.className = "pane pane-html";
        pane.setAttribute("data-side", "translated");
        const link = document.createElement("a");
        link.className = "arxiv-hit";
        link.href = "https://arxiv.org/abs/2402.12345";
        link.textContent = "arXiv:2402.12345";
        const blank = document.createElement("p");
        blank.textContent = "plain text";
        pane.append(link, blank);
        document.body.appendChild(pane);

        taskStore.upsertDetail(
            snap("t_ax_b", { status: "done", arxiv_id: "2301.00001" }),
        );

        const [panesEl] = createSignal<HTMLDivElement | undefined>(pane);
        let overlay!: ReturnType<typeof createOverlayHost>;
        createRoot((dispose) => {
            cleanup = dispose;
            const store = createReaderStore({ taskId: () => "t_ax_b" });
            store.setMode("translated");
            overlay = createOverlayHost();
            const nav = createNavController(store, overlay);
            createCommandBus(store, nav, overlay, {
                panesEl,
                liveEl: () => undefined,
            });
        });

        // 普通左键命中链接 → 阻止原生跳转并开卡
        const leftClick = new MouseEvent("click", {
            bubbles: true,
            cancelable: true,
            button: 0,
        });
        link.dispatchEvent(leftClick);
        expect(leftClick.defaultPrevented).toBe(true);
        const axCard = overlay.activeCard();
        expect(axCard?.kind === "arxiv" ? axCard.id : undefined).toBe(
            "2402.12345",
        );

        // 点击空白处 → 关闭 arxivCard
        const blankClick = new MouseEvent("click", {
            bubbles: true,
            cancelable: true,
            button: 0,
        });
        blank.dispatchEvent(blankClick);
        expect(blankClick.defaultPrevented).toBe(false);
        expect(overlay.activeCard()).toBeNull();

        // ⌘/Ctrl+Click → 不阻止默认行为（放行原生 <a> 新标签）
        const modClick = new MouseEvent("click", {
            bubbles: true,
            cancelable: true,
            button: 0,
            ...ACCEL,
        });
        link.dispatchEvent(modClick);
        expect(modClick.defaultPrevented).toBe(false);
        expect(overlay.activeCard()).toBeNull();

        // 中键点击 → 放行原生新标签
        const midClick = new MouseEvent("click", {
            bubbles: true,
            cancelable: true,
            button: 1,
        });
        link.dispatchEvent(midClick);
        expect(midClick.defaultPrevented).toBe(false);
        expect(overlay.activeCard()).toBeNull();

        // 非折叠选区 → 不弹卡
        const sel = window.getSelection()!;
        const r = document.createRange();
        r.setStart(link.firstChild!, 0);
        r.setEnd(link.firstChild!, 5);
        sel.removeAllRanges();
        sel.addRange(r);
        const selClick = new MouseEvent("click", {
            bubbles: true,
            cancelable: true,
            button: 0,
        });
        link.dispatchEvent(selClick);
        expect(selClick.defaultPrevented).toBe(false);
        expect(overlay.activeCard()).toBeNull();
    });

    it("arxivCard 与 latexCard / share 互斥，悬停在他卡打开时跳过", async () => {
        vi.useFakeTimers();
        const pane = document.createElement("div");
        pane.className = "pane pane-html";
        pane.setAttribute("data-side", "translated");
        const link = document.createElement("a");
        link.className = "arxiv-hit";
        link.href = "https://arxiv.org/abs/2402.12345";
        link.textContent = "arXiv:2402.12345";
        pane.append(link);
        document.body.appendChild(pane);

        taskStore.upsertDetail(
            snap("t_ax_mutex", { status: "done", arxiv_id: "2301.00001" }),
        );

        const [panesEl] = createSignal<HTMLDivElement | undefined>(pane);
        let overlay!: ReturnType<typeof createOverlayHost>;
        createRoot((dispose) => {
            cleanup = dispose;
            const store = createReaderStore({ taskId: () => "t_ax_mutex" });
            store.setMode("translated");
            overlay = createOverlayHost();
            const nav = createNavController(store, overlay);
            createCommandBus(store, nav, overlay, {
                panesEl,
                liveEl: () => undefined,
            });
        });

        // 打开 arxivCard 后打开 latexCard → arxivCard 被收起
        link.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                cancelable: true,
                button: 0,
            }),
        );
        expect(overlay.activeCard()?.kind).toBe("arxiv");
        overlay.setCard({
            kind: "latex",
            rect: new DOMRect(0, 0, 10, 10),
            tex: { tex: "x", approx: false },
            inline: false,
        });
        expect(overlay.activeCard()?.kind).toBe("latex");

        // latexCard 打开期间悬停 arXiv 链接不触发互斥顶替
        link.dispatchEvent(new Event("pointerover", { bubbles: true }));
        await vi.advanceTimersByTimeAsync(HOVER_OPEN_DELAY + 20);
        expect(overlay.activeCard()?.kind).toBe("latex");

        // 打开 share 卡片 → latexCard 被收起
        overlay.toggleShare();
        expect(overlay.activeCard()?.kind).toBe("share");

        // 左键显式点 arXiv 链接 → share 被收起、打开 arxivCard
        link.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                cancelable: true,
                button: 0,
            }),
        );
        const cur = overlay.activeCard();
        expect(cur?.kind === "arxiv" ? cur.id : undefined).toBe("2402.12345");
    });

    it("overlayHost registerTriggerMatch 豁免触发链接，外侧 pointerdown 关卡并抑制穿透点击", () => {
        const trigger = document.createElement("a");
        trigger.className = "arxiv-hit";
        document.body.appendChild(trigger);
        const outside = document.createElement("div");
        document.body.appendChild(outside);
        const onDismiss = vi.fn();

        const dispose = render(() => {
            const ov = createOverlayHost();
            ov.registerTriggerMatch(
                (t) => t.closest(".pane a[href], a.arxiv-hit") != null,
            );
            ov.setCard({
                kind: "arxiv",
                id: "2402.12345",
                rect: { left: 10, right: 50, top: 10, bottom: 30 },
                onDismiss,
            });
            return PopoverCard({
                rect: { left: 10, right: 50, top: 10, bottom: 30 },
                class: "cite-card",
                ariaLabel: "2402.12345",
                children: "card",
            });
        }, document.body);
        cleanup = dispose;

        const pop = document.body.querySelector(".reader-pop")!;
        pop.dispatchEvent(makePointerEvent("pointerdown"));
        expect(onDismiss).not.toHaveBeenCalled();

        trigger.dispatchEvent(makePointerEvent("pointerdown"));
        expect(onDismiss).not.toHaveBeenCalled();

        outside.dispatchEvent(makePointerEvent("pointerdown"));
        expect(onDismiss).toHaveBeenCalledTimes(1);
    });
});

describe("Track B: FloatBar 顺序、chunk.retx 与 sel.arxiv 互斥", () => {
    it("常规单段选区按固定顺序含 chunk.retx；多段选区隐去 chunk.retx；arXiv ID 互斥", () => {
        document.body.innerHTML = `
          <div class="pane pane-html" data-side="translated">
            <div class="pane-html-body">
              <section data-chunk="1"><p>First paragraph arXiv:2402.00099</p></section>
              <section data-chunk="2"><p>Second paragraph</p></section>
            </div>
          </div>`;
        const pane = document.querySelector<HTMLDivElement>(".pane")!;
        const body = document.querySelector<HTMLDivElement>(".pane-html-body")!;
        const p1 = body.querySelector('[data-chunk="1"] p')!;
        const p2 = body.querySelector('[data-chunk="2"] p')!;

        let cmd!: ReturnType<typeof createCommandBus>;
        createRoot((dispose) => {
            cleanup = dispose;
            const handle = {
                kind: "html" as const,
                side: "translated" as const,
                el: pane,
                bodyEl: body,
                pages: () => [],
                gotoPage: vi.fn(),
                capture: () => ({ page: 1, fraction: 0 }),
                jump: vi.fn(),
                scrollTopFor: () => 0,
            };
            const dual = {
                chunks: [
                    { seq: 1, en: "First EN", zh: "第一段" },
                    { seq: 2, en: "Second EN", zh: "第二段" },
                ],
            };
            const store = {
                taskId: () => "t_fb",
                core: () => null,
                task: () => null,
                summary: () => null,
                info: () => ({
                    view: "html",
                    alignment: { kind: "pages" },
                    documents: {},
                }),
                dual: () => dual,
                mode: () => "translated",
                syncing: () => true,
                zoom: () => "page-width",
                active: () => "translated",
                swapped: () => false,
                handles: () => ({ translated: handle }),
                paneVisible: (s: string) => s === "translated",
                view: () => "html",
                bodyOf: (s: string) => (s === "translated" ? body : undefined),
                sideOfHit: () => "translated",
                dualByKey: () =>
                    new Map(dual.chunks.map((c) => [String(c.seq), c])),
                seqIndexEn: () => undefined,
                seqIndexZh: () => undefined,
                sentmapIndex: () => null,
                retxPending: new Set<number>(),
                bibIndex: () => ({
                    size: 0,
                    entries: () => [],
                    lookup: () => undefined,
                }),
                citeMeta: () => undefined,
                keptKeys: () => new Set<string>(),
                toggleKeep: vi.fn(),
                ensureRefMeta: vi.fn(),
                canRetranslate: () => true,
                retranslateChunk: vi.fn(),
                setHandles: vi.fn(),
                setMode: vi.fn(),
                setActive: vi.fn(),
                setSyncing: vi.fn(),
                setZoom: vi.fn(),
            } as unknown as ReturnType<typeof createReaderStore>;
            const overlay = createOverlayHost();
            const nav = createNavController(store, overlay);
            cmd = createCommandBus(store, nav, overlay, {
                panesEl: () => pane,
                liveEl: () => undefined,
            });
        });

        const sel = window.getSelection()!;
        // 单段常规选区 → sel.copy, sel.copyPair, sel.copyTex, sel.find, chunk.retx
        const r1 = document.createRange();
        r1.setStart(p1.firstChild!, 0);
        r1.setEnd(p1.firstChild!, 5);
        sel.removeAllRanges();
        sel.addRange(r1);
        expect(cmd.barItemsFor(r1).map((i) => i.id)).toEqual([
            "sel.copy",
            "sel.copyPair",
            "sel.copyTex",
            "sel.find",
            "chunk.retx",
        ]);
        expect(
            cmd.barItemsFor(r1).find((i) => i.id === "sel.copyPair")?.title,
        ).toBe(t.menu.sel.copyPairTip);
        expect(
            cmd.barItemsFor(r1).find((i) => i.id === "sel.copyTex")?.title,
        ).toBe(t.menu.sel.copyTexTip);

        // 多段选区 → 隐去 chunk.retx
        const rMulti = document.createRange();
        rMulti.setStart(p1.firstChild!, 0);
        rMulti.setEnd(p2.firstChild!, 6);
        sel.removeAllRanges();
        sel.addRange(rMulti);
        expect(cmd.barItemsFor(rMulti).map((i) => i.id)).not.toContain(
            "chunk.retx",
        );

        // 选中 arXiv ID → 置顶 sel.arxiv 并抑制 sel.copyPair / sel.copyTex / chunk.retx
        const rAx = document.createRange();
        rAx.setStart(p1.firstChild!, 16);
        rAx.setEnd(p1.firstChild!, 32);
        sel.removeAllRanges();
        sel.addRange(rAx);
        expect(cmd.barItemsFor(rAx).map((i) => i.id)).toEqual([
            "sel.arxiv",
            "sel.copy",
            "sel.find",
        ]);
    });
});

describe("Track B: DOM/HTML 公式交互守卫 + 展示公式微标 + approx 回退", () => {
    const setupDom = () => {
        document.body.innerHTML = `
          <div class="pane pane-html" data-side="original">
            <div class="pane-html-body">
              <p>Text <span class="katex" id="inlineM"><math><semantics><annotation encoding="application/x-tex">x+1</annotation></semantics></math></span></p>
              <div class="katex-display" id="dispExact"><span class="katex"><math><semantics><annotation encoding="application/x-tex">E=mc^2</annotation></semantics></math></span></div>
              <math display="block" id="dispBare"><mrow><mi>y</mi></mrow></math>
            </div>
          </div>`;
        const pane = document.querySelector<HTMLDivElement>(".pane")!;
        const body = document.querySelector<HTMLDivElement>(".pane-html-body")!;
        let card: LatexCardState | null = null;
        let openCard = false;
        let detach!: () => void;
        let host!: ReturnType<typeof createCopyLatexHost>;
        createRoot((dispose) => {
            const store = createReaderStore({ taskId: () => "t_math" });
            store.setHandles({
                original: {
                    kind: "html",
                    side: "original",
                    el: pane,
                    bodyEl: body,
                    pages: () => [],
                    gotoPage: vi.fn(),
                    capture: () => ({ page: 1, fraction: 0 }),
                    jump: vi.fn(),
                    scrollTopFor: () => 0,
                } as never,
            });
            const reg = registerCommands(new Registry<CmdCtx>());
            host = createCopyLatexHost({
                store,
                reg,
                setLatexCard: (v) => {
                    card = v;
                },
                hasOpenCard: () => openCard,
            });
            detach = host.attachMathClick();
            cleanup = () => {
                detach();
                dispose();
            };
        });
        return {
            pane,
            body,
            host,
            getCard: () => card,
            resetCard: () => {
                card = null;
            },
            setOpenCard: (v: boolean) => {
                openCard = v;
            },
        };
    };

    it("行内公式普通左键不弹卡；Alt+Click 直接复制；展示公式拖拽不误弹；点击开卡", async () => {
        const s = setupDom();
        const inlineM = document.getElementById("inlineM")!;
        const disp = document.getElementById("dispExact")!;
        const write = vi.spyOn(navigator.clipboard, "writeText");

        // 行内普通左键让位
        inlineM.dispatchEvent(
            makePointerEvent("pointerdown", { clientX: 10, clientY: 10 }),
        );
        inlineM.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                cancelable: true,
                button: 0,
                clientX: 10,
                clientY: 10,
            }),
        );
        expect(s.getCard()).toBeNull();

        // 行内 Alt+Click 直复制
        inlineM.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                cancelable: true,
                button: 0,
                altKey: true,
                clientX: 10,
                clientY: 10,
            }),
        );
        await Promise.resolve();
        expect(write).toHaveBeenCalledWith("x+1");
        expect(s.getCard()).toBeNull();

        // 展示公式拖拽 >5px（detail=1 真实指针点击）不误弹
        disp.dispatchEvent(
            makePointerEvent("pointerdown", { clientX: 10, clientY: 10 }),
        );
        disp.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                cancelable: true,
                button: 0,
                detail: 1,
                clientX: 30,
                clientY: 10,
            }),
        );
        expect(s.getCard()).toBeNull();

        // 旧拖拽残留的 downPt 不误杀键盘/无障碍合成点击（detail=0）
        disp.dispatchEvent(
            makePointerEvent("pointerdown", { clientX: 10, clientY: 10 }),
        );
        disp.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                cancelable: true,
                button: 0,
                detail: 0,
                clientX: 80,
                clientY: 80,
            }),
        );
        expect(s.getCard()?.tex?.tex).toBe("E=mc^2");
        s.resetCard();

        // 展示公式普通左键开卡
        disp.dispatchEvent(
            makePointerEvent("pointerdown", { clientX: 10, clientY: 10 }),
        );
        disp.dispatchEvent(
            new MouseEvent("click", {
                bubbles: true,
                cancelable: true,
                button: 0,
                detail: 1,
                clientX: 11,
                clientY: 11,
            }),
        );
        expect(s.getCard()?.tex?.tex).toBe("E=mc^2");
        expect(s.getCard()?.inline).toBe(false);
    });

    it("无 id DOM 展示公式切换不串台「已复制」，异步剪贴板过期结果直接丢弃", async () => {
        vi.useFakeTimers();
        const s = setupDom();
        const d1 = document.createElement("div");
        d1.className = "katex-display";
        d1.innerHTML =
            '<span class="katex"><math><semantics><annotation encoding="application/x-tex">a=1</annotation></semantics></math></span>';
        const d2 = document.createElement("div");
        d2.className = "katex-display";
        d2.innerHTML =
            '<span class="katex"><math><semantics><annotation encoding="application/x-tex">b=2</annotation></semantics></math></span>';
        s.body.append(d1, d2);

        const flushMove = () => vi.advanceTimersByTime(16);

        // 1) 同侧两个无 id 展示公式：d1 闪「已复制」后移到 d2，微标立即复原
        d1.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 10, clientY: 10 }),
        );
        flushMove();
        const btn = document.querySelector<HTMLButtonElement>(".math-tex-btn")!;
        btn.click();
        await Promise.resolve();
        await Promise.resolve();
        expect(btn.textContent).toBe(t.reader.copyLatex.copied);

        d2.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 50, clientY: 50 }),
        );
        flushMove();
        expect(btn.textContent).toBe(t.reader.copyLatex.chip);
        expect(btn.dataset.copied).toBeUndefined();

        // 2) 异步结果过期：在 d1 点击触发延迟 writeText，期间切换到 d2，resolve 后不闪 d2
        let resolveCopy!: () => void;
        vi.spyOn(navigator.clipboard, "writeText").mockImplementationOnce(
            () => new Promise<void>((r) => (resolveCopy = r)),
        );
        d1.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 10, clientY: 10 }),
        );
        flushMove();
        btn.click();
        d2.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 50, clientY: 50 }),
        );
        flushMove();
        resolveCopy();
        await Promise.resolve();
        await Promise.resolve();
        expect(btn.textContent).toBe(t.reader.copyLatex.chip);

        // 3) ⌘/Ctrl 悬停与弹出卡片存在时不显示微标；document pointerleave 立即收起
        s.setOpenCard(true);
        d1.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 10, clientY: 10 }),
        );
        flushMove();
        expect(document.querySelector(".math-tex-btn")).toBeNull();
        s.setOpenCard(false);

        d1.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 10, clientY: 10 }),
        );
        flushMove();
        expect(document.querySelector(".math-tex-btn")).not.toBeNull();
        document.dispatchEvent(makePointerEvent("pointerleave"));
        expect(document.querySelector(".math-tex-btn")).toBeNull();
    });

    it("展示公式悬停显 .math-tex-btn，点击复制并闪 1.2s；无源/approx 回退开 LatexCard", async () => {
        vi.useFakeTimers();
        const s = setupDom();
        const disp = document.getElementById("dispExact")!;
        const write = vi.spyOn(navigator.clipboard, "writeText");

        disp.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 20, clientY: 20 }),
        );
        vi.advanceTimersByTime(16);
        const btn = document.querySelector<HTMLButtonElement>(".math-tex-btn");
        expect(btn).not.toBeNull();
        expect(btn!.textContent).toBe(t.reader.copyLatex.chip);

        btn!.click();
        await Promise.resolve();
        await Promise.resolve();
        expect(write).toHaveBeenCalledWith("E=mc^2");
        expect(btn!.textContent).toBe(t.reader.copyLatex.copied);
        expect(s.getCard()).toBeNull();

        vi.advanceTimersByTime(1200);
        expect(btn!.textContent).toBe(t.reader.copyLatex.chip);

        // 裸 MathML（mathml-to-latex 近似重构或无源）→ 回退开 LatexCard
        const bare = document.getElementById("dispBare")!;
        bare.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 40, clientY: 40 }),
        );
        vi.advanceTimersByTime(16);
        const btn2 =
            document.querySelector<HTMLButtonElement>(".math-tex-btn")!;
        btn2.click();
        await vi.waitFor(() => {
            expect(s.getCard()).not.toBeNull();
        });
    });
});

describe("Track B: PDF d=1 展示公式叠加框 & alignController 让位", () => {
    it("悬停 PDF d=1 展示公式时清句级高亮并绘制 .sa-box.sa-math，点击微标直复制", async () => {
        vi.useFakeTimers();
        const pane = document.createElement("div");
        pane.className = "pane pane-pdf";
        pane.setAttribute("data-side", "original");
        const page = document.createElement("div");
        page.className = "page";
        page.setAttribute("data-page-number", "1");
        page.getBoundingClientRect = () =>
            ({
                left: 0,
                top: 0,
                right: 1000,
                bottom: 1000,
                width: 1000,
                height: 1000,
            }) as DOMRect;
        pane.appendChild(page);
        document.body.appendChild(pane);

        const ov = createPdfSentOverlay({
            eventBus: makeBus(),
            viewer: { container: pane },
            pageDiv: (p) => (p === 1 ? page : undefined),
        });
        const smIdx = buildSentMapIndex({
            v: 2,
            sents: [
                {
                    id: 1,
                    s: 1,
                    e: [[1, 1000, 1000, 9000, 3000]],
                    z: [[1, 1000, 1000, 9000, 3000]],
                },
            ],
            maths: [
                {
                    id: 10,
                    s: 1,
                    tok: "M1",
                    d: 1,
                    e: [[1, 2000, 1500, 8000, 2500]],
                    z: [[1, 2000, 1500, 8000, 2500]],
                },
            ],
        });

        const pdfHandle = {
            kind: "pdf" as const,
            side: "original" as const,
            el: pane,
            sentOverlay: ov,
            destIndex: undefined,
            pages: () => [],
            gotoPage: vi.fn(),
            capture: () => ({ page: 1, fraction: 0 }),
            jump: vi.fn(),
            scrollTopFor: () => 0,
        };

        const align = createPdfAlignBinding({
            sentmapIndex: () => smIdx,
            handleOf: (s) => (s === "en" ? (pdfHandle as never) : null),
            ensureDstVisible: () => undefined,
            onNavBegin: () => undefined,
            onJumpSettled: () => undefined,
            recordJump: () => undefined,
            mapPos: (p) => p,
        });
        align.attachSide("en", pane);
        // 先经真实指针移动悬停句框 (500, 120)，建立 alignController 悬停态并绘制 .sa-box.sa-hot
        page.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 500, clientY: 120 }),
        );
        expect(page.querySelectorAll(".sa-box.sa-hot")).toHaveLength(1);

        let card: LatexCardState | null = null;
        const write = vi.spyOn(navigator.clipboard, "writeText");
        createRoot((dispose) => {
            const store = {
                taskId: () => "t_pdf_m",
                view: () => "pdf",
                dual: () => ({
                    chunks: [
                        {
                            seq: 1,
                            en: "[[M1]]",
                            zh: "[[M1]]",
                            ph: { M1: "a^2+b^2=c^2" },
                        },
                    ],
                }),
                sentmapIndex: () => smIdx,
                handles: () => ({ original: pdfHandle }),
            } as unknown as ReturnType<typeof createReaderStore>;
            const reg = registerCommands(new Registry<CmdCtx>());
            const host = createCopyLatexHost({
                store,
                reg,
                setLatexCard: (v) => {
                    card = v;
                },
            });
            const detach = host.attachMathClick();
            cleanup = () => {
                detach();
                align.dispose();
                ov.dispose();
                dispose();
            };
        });

        // 指针落到展示公式框 (500, 200) → 句级 hot 清除、绘制 sa-math、出微标
        vi.advanceTimersByTime(60);
        page.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 500, clientY: 200 }),
        );
        vi.advanceTimersByTime(16);
        expect(page.querySelectorAll(".sa-box.sa-hot")).toHaveLength(0);
        expect(page.querySelectorAll(".sa-box.sa-math")).toHaveLength(1);
        const btn = document.querySelector<HTMLButtonElement>(".math-tex-btn")!;
        expect(btn).not.toBeNull();
        btn.click();
        await Promise.resolve();
        await Promise.resolve();
        expect(write).toHaveBeenCalledWith("a^2+b^2=c^2");
        expect(btn.textContent).toBe(t.reader.copyLatex.copied);
        expect(card).toBeNull();

        // ⌘/Ctrl 态抢占：立即清理悬停微标与 math 槽，避免遮挡 inspect
        const ann = document.createElement("div");
        ann.className = "annotationLayer";
        page.appendChild(ann);
        // 悬停 .annotationLayer 内的展示公式不再抑制微标
        ann.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 500, clientY: 200 }),
        );
        vi.advanceTimersByTime(16);
        expect(page.querySelectorAll(".sa-box.sa-math")).toHaveLength(1);
        expect(document.querySelector(".math-tex-btn")).not.toBeNull();
        // 外置微标置于公式框上方右上缘 (rect.top=150, h=22 → top=126)
        const chipPos =
            document.querySelector<HTMLButtonElement>(".math-tex-btn")!;
        expect(parseFloat(chipPos.style.top)).toBe(150 - 22 - 2);
        // 紧贴 sticky 顶栏时自动翻至公式框下方 (rect.bottom + 2)（滚动/重排先隐藏旧微标再悬停）
        pane.getBoundingClientRect = () =>
            ({
                left: 0,
                top: 140,
                right: 1000,
                bottom: 1000,
                width: 1000,
                height: 860,
            }) as DOMRect;
        window.dispatchEvent(new Event("resize"));
        ann.dispatchEvent(
            makePointerEvent("pointermove", { clientX: 500, clientY: 200 }),
        );
        vi.advanceTimersByTime(16);
        expect(parseFloat(chipPos.style.top)).toBe(250 + 2);
        pane.getBoundingClientRect = () =>
            ({
                left: 0,
                top: 0,
                right: 1000,
                bottom: 1000,
                width: 1000,
                height: 1000,
            }) as DOMRect;

        const origEfp = document.elementFromPoint;
        (
            document as unknown as {
                elementFromPoint?: (x: number, y: number) => Element | null;
            }
        ).elementFromPoint = () => null;
        try {
            pane.dispatchEvent(
                makePointerEvent("pointermove", {
                    clientX: 50,
                    clientY: 50,
                    ...ACCEL,
                }),
            );
            vi.advanceTimersByTime(16);
            expect(page.querySelectorAll(".sa-box.sa-math")).toHaveLength(0);
            expect(document.querySelector(".math-tex-btn")).toBeNull();

            // 移出公式 → 延迟清理保持干净
            pane.dispatchEvent(
                makePointerEvent("pointermove", { clientX: 50, clientY: 50 }),
            );
            vi.advanceTimersByTime(166);
            expect(page.querySelectorAll(".sa-box.sa-math")).toHaveLength(0);
            expect(document.querySelector(".math-tex-btn")).toBeNull();
        } finally {
            (
                document as unknown as {
                    elementFromPoint?: (x: number, y: number) => Element | null;
                }
            ).elementFromPoint = origEfp;
        }
    });
});

describe("Track B: LatexCard 自动聚焦、CiteCardBody 复制、inspect openMathAt", () => {
    it("LatexCard 开卡后自动聚焦 .latex-copy 按钮", async () => {
        const dispose = render(
            () =>
                LatexCard({
                    rect: { left: 10, right: 50, top: 10, bottom: 30 },
                    tex: { tex: "\\alpha", approx: false },
                    onClose: vi.fn(),
                }),
            document.body,
        );
        cleanup = dispose;
        await Promise.resolve();
        const btn =
            document.body.querySelector<HTMLButtonElement>(".latex-copy");
        expect(btn).not.toBeNull();
        expect(document.activeElement).toBe(btn);
    });

    it("CiteCardBody 脚部含无边框复制按钮并复制引用文本", async () => {
        const write = vi.spyOn(navigator.clipboard, "writeText");
        const dispose = render(
            () =>
                CiteCardBody({
                    entry: {
                        label: "[1]",
                        text: "Vaswani et al. Attention is all you need.",
                    },
                    onJump: vi.fn(),
                }),
            document.body,
        );
        cleanup = dispose;
        const btn =
            document.body.querySelector<HTMLButtonElement>(".cite-card-copy");
        expect(btn).not.toBeNull();
        btn!.click();
        await Promise.resolve();
        await Promise.resolve();
        expect(write).toHaveBeenCalledWith(
            "Vaswani et al. Attention is all you need.",
        );
        expect(toast.toasts().at(-1)?.text).toBe(t.reader.copied);
    });

    it("attachInspect 在提供 openMathAt 时 ⌘/Ctrl+Click 公式并吞掉事件", () => {
        const root = document.createElement("div");
        root.className = "panes";
        const pane = document.createElement("div");
        pane.className = "pane";
        pane.setAttribute("data-side", "original");
        const body = document.createElement("div");
        const m = document.createElement("span");
        m.className = "katex";
        body.appendChild(m);
        pane.appendChild(body);
        root.appendChild(pane);
        document.body.appendChild(root);

        const openMathAt = vi.fn(() => true);
        const insp = attachInspect({
            rootEl: () => root,
            handleOf: () => ({
                el: pane,
                bodyEl: body,
                inspectAt: () => false,
            }),
            mirror: vi.fn(),
            openMathAt,
        });
        cleanup = () => insp.dispose();

        const ev = new MouseEvent("click", {
            bubbles: true,
            cancelable: true,
            detail: 1,
            clientX: 12,
            clientY: 14,
            ...ACCEL,
        });
        m.dispatchEvent(ev);
        expect(openMathAt).toHaveBeenCalledWith(m, "original", 12, 14);
        expect(ev.defaultPrevented).toBe(true);
    });
});
