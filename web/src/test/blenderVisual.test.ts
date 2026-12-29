// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { createSignal } from "solid-js";
import { render } from "solid-js/web";

vi.mock("pdfjs-dist", () => ({
    AnnotationEditorType: { NONE: 0, HIGHLIGHT: 9 },
}));

import {
    DarkBlender,
    resetDarkBlenderPoolsForTest,
} from "../reader/pdf/blender";
import { applyPdfTheme } from "../reader/pdf/pdfTheme";
import { paperRenderMode, resolvePaper } from "../theme/palette";
import { paperTheme } from "../theme/preferences";
import { PAPER_THEMES, type PaperThemeChoice } from "../theme/catalog";
import {
    clampSideWidth,
    PdfSidebar,
    SIDE_WIDTH_DEFAULT,
    SIDE_WIDTH_KEY,
    SIDE_WIDTH_MAX,
    SIDE_WIDTH_MIN,
    thumbWidthFor,
} from "../reader/panes/PdfChrome";

function rgbToLab(hex: string): [number, number, number] {
    const rgb = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
    const lin = rgb.map((v) =>
        v < 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4),
    );
    const x =
        0.41239079926595934 * lin[0]! +
        0.357584339383878 * lin[1]! +
        0.1804807884018343 * lin[2]!;
    const y =
        0.21263900587151027 * lin[0]! +
        0.715168678767756 * lin[1]! +
        0.07219231536073371 * lin[2]!;
    const z =
        0.01933081871559182 * lin[0]! +
        0.11919477979462598 * lin[1]! +
        0.9505321522496607 * lin[2]!;
    const x50 =
        1.0479298208405488 * x +
        0.022946793341019088 * y -
        0.05019222954313557 * z;
    const y50 =
        0.029627815688159344 * x +
        0.990434484573249 * y -
        0.01707382502938514 * z;
    const z50 =
        -0.009243058152591178 * x +
        0.015055144896577895 * y +
        0.7518742899580008 * z;
    const D50 = [0.3457 / 0.3585, 1.0, (1.0 - 0.3457 - 0.3585) / 0.3585];
    const f = [x50, y50, z50].map((v, i) => {
        const t = v / D50[i]!;
        return t > 216 / 24389 ? Math.cbrt(t) : ((24389 / 27) * t + 16) / 116;
    });
    return [116 * f[1]! - 16, 500 * (f[0]! - f[1]!), 200 * (f[1]! - f[2]!)];
}

function makeCtx() {
    let fill = "#000000";
    const alphaStack: number[] = [];
    const ctx: Record<string, unknown> = {
        canvas: { width: 800, height: 1000 },
        globalAlpha: 1,
        globalCompositeOperation: "source-over",
        lineWidth: 1,
        save: vi.fn(() => alphaStack.push(ctx.globalAlpha as number)),
        restore: vi.fn(() => {
            if (alphaStack.length) ctx.globalAlpha = alphaStack.pop();
        }),
        beginPath: vi.fn(),
        moveTo: vi.fn(),
        lineTo: vi.fn(),
        rect: vi.fn(),
        bezierCurveTo: vi.fn(),
        quadraticCurveTo: vi.fn(),
        arc: vi.fn(),
        fill: vi.fn(),
        fillRect: vi.fn(),
        fillText: vi.fn(),
        stroke: vi.fn(),
        strokeRect: vi.fn(),
        drawImage: vi.fn(),
        putImageData: vi.fn(),
        getImageData: vi.fn((_x: number, _y: number, w: number, h: number) => ({
            data: new Uint8ClampedArray(w * h * 4),
            width: w,
            height: h,
        })),
        getTransform: vi.fn(() => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 })),
    };
    Object.defineProperty(ctx, "fillStyle", {
        configurable: true,
        get: () => fill,
        set: (v: string) => {
            fill = v;
        },
    });
    Object.defineProperty(ctx, "strokeStyle", {
        configurable: true,
        get: () => fill,
        set: () => {},
    });
    return {
        ctx: ctx as unknown as CanvasRenderingContext2D,
        getFill: () => fill,
        drawImage: ctx.drawImage as ReturnType<typeof vi.fn>,
    };
}

afterEach(() => {
    document.body.innerHTML = "";
    resetDarkBlenderPoolsForTest();
    paperTheme.set("none");
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe("DarkBlender gamut mapping, 64x64 probe, and 15-theme paperRenderMode", () => {
    it("暗纸面浅色底纹（L > 85）平滑压暗而非拉到 L≈78", () => {
        const { ctx, getFill } = makeCtx();
        const blender = new DarkBlender(ctx, {
            background: "#17140f",
            foreground: "#e6ddcb",
        });

        for (const fillHex of ["#fff9db", "#e8f4fd", "#fce8e6"]) {
            ctx.fillStyle = fillHex;
            const [L] = rgbToLab(getFill());
            expect(L, fillHex).toBeGreaterThan(10);
            expect(L, fillHex).toBeLessThanOrEqual(27);
        }
        blender.detach();
    });

    it("onedark 暗纸面浅色底纹保留色阶且不低于背景亮度", () => {
        const { ctx, getFill } = makeCtx();
        const blender = new DarkBlender(ctx, {
            background: "#282c34",
            foreground: "#abb2bf",
        });
        const [bgL] = rgbToLab("#282c34");
        // 均满足 chroma > 10 且 L: #fff9db > #d4ebff > #f8d2cd
        const mapped = ["#fff9db", "#d4ebff", "#f8d2cd"].map((hex) => {
            ctx.fillStyle = hex;
            return rgbToLab(getFill())[0];
        });
        for (const L of mapped) {
            expect(L).toBeGreaterThan(bgL);
            expect(L).toBeLessThanOrEqual(bgL + 13);
        }
        expect(mapped[0]!).toBeLessThan(mapped[1]!);
        expect(mapped[1]!).toBeLessThan(mapped[2]!);
        blender.detach();
    });

    it("#0000ff 经二分彩度色域映射保持 Lab 色相角（不硬裁切偏紫）", () => {
        const { ctx, getFill } = makeCtx();
        const blender = new DarkBlender(ctx, {
            background: "#17140f",
            foreground: "#e6ddcb",
        });

        ctx.fillStyle = "#0000ff";
        const out = getFill();
        const origLab = rgbToLab("#0000ff");
        const outLab = rgbToLab(out);
        const hue = (lab: [number, number, number]) =>
            ((Math.atan2(lab[2], lab[1]) * 180) / Math.PI + 360) % 360;
        const diff = Math.abs(hue(outLab) - hue(origLab));
        const hueDiff = Math.min(diff, 360 - diff);
        expect(out.toLowerCase()).not.toBe("#ce86ff");
        expect(hueDiff).toBeLessThan(1.5);
        blender.detach();
    });

    it("distinctColors 忽略透明像素（alpha < 32），双色透明图仍走 replace", () => {
        const pixels = new Uint8ClampedArray([
            0,
            0,
            0,
            255, // 黑墨
            255,
            255,
            255,
            255, // 白底
            12,
            34,
            56,
            0, // 全透明脏像素
            99,
            88,
            77,
            16, // 低 alpha 脏像素
        ]);
        const putImageData = vi.fn();
        const scratchCtx = {
            clearRect: vi.fn(),
            drawImage: vi.fn(),
            getImageData: vi.fn(() => ({ data: pixels, width: 2, height: 2 })),
            putImageData,
        };
        const origCreate = document.createElement.bind(document);
        vi.spyOn(document, "createElement").mockImplementation(
            (tag: string) => {
                const el = origCreate(tag);
                if (tag === "canvas") {
                    vi.spyOn(
                        el as HTMLCanvasElement,
                        "getContext",
                    ).mockReturnValue(
                        scratchCtx as unknown as CanvasRenderingContext2D,
                    );
                }
                return el;
            },
        );

        const { ctx } = makeCtx();
        const blender = new DarkBlender(ctx, {
            background: "#17140f",
            foreground: "#e6ddcb",
        });
        blender.pageWidth = 800;
        blender.pageHeight = 1000;
        ctx.drawImage({ width: 2, height: 2 } as HTMLCanvasElement, 0, 0, 2, 2);

        // 走 replace 会调用 putImageData 并把黑/白替换成纸色前/背景
        expect(putImageData).toHaveBeenCalledTimes(1);
        expect(pixels[0]).toBe(0xe6);
        expect(pixels[4]).toBe(0x17);
        blender.detach();
    });

    it("全透明图（distinctColors === 0）跳过 replace/putImageData/drawImage", () => {
        const pixels = new Uint8ClampedArray([
            0, 0, 0, 0, 255, 255, 255, 0, 12, 34, 56, 10, 99, 88, 77, 16,
        ]);
        const putImageData = vi.fn();
        const scratchCtx = {
            clearRect: vi.fn(),
            drawImage: vi.fn(),
            getImageData: vi.fn(() => ({ data: pixels, width: 2, height: 2 })),
            putImageData,
        };
        const origCreate = document.createElement.bind(document);
        vi.spyOn(document, "createElement").mockImplementation(
            (tag: string) => {
                const el = origCreate(tag);
                if (tag === "canvas") {
                    vi.spyOn(
                        el as HTMLCanvasElement,
                        "getContext",
                    ).mockReturnValue(
                        scratchCtx as unknown as CanvasRenderingContext2D,
                    );
                }
                return el;
            },
        );

        const { ctx, drawImage } = makeCtx();
        const blender = new DarkBlender(ctx, {
            background: "#17140f",
            foreground: "#e6ddcb",
        });
        blender.pageWidth = 800;
        blender.pageHeight = 1000;
        ctx.drawImage({ width: 2, height: 2 } as HTMLCanvasElement, 0, 0, 2, 2);

        expect(putImageData).not.toHaveBeenCalled();
        expect(drawImage).not.toHaveBeenCalled();
        blender.detach();
    });

    it("彩色照片仅走 64x64 探测画布并以 globalAlpha *= 0.85 直接透绘，不分配 scratchCanvas", () => {
        const created: HTMLCanvasElement[] = [];
        const colorPixels = new Uint8ClampedArray(64 * 64 * 4);
        for (let i = 0; i < 64 * 64; i++) {
            colorPixels[i * 4] = (i * 37) % 255;
            colorPixels[i * 4 + 1] = (i * 71) % 255;
            colorPixels[i * 4 + 2] = (i * 113) % 255;
            colorPixels[i * 4 + 3] = 255;
        }
        const putImageData = vi.fn();
        const mockCtx = {
            clearRect: vi.fn(),
            drawImage: vi.fn(),
            getImageData: vi.fn(
                (_x: number, _y: number, w: number, h: number) => ({
                    data: colorPixels.slice(0, w * h * 4),
                    width: w,
                    height: h,
                }),
            ),
            putImageData,
        };
        const origCreate = document.createElement.bind(document);
        vi.spyOn(document, "createElement").mockImplementation(
            (tag: string) => {
                const el = origCreate(tag);
                if (tag === "canvas") {
                    created.push(el as HTMLCanvasElement);
                    vi.spyOn(
                        el as HTMLCanvasElement,
                        "getContext",
                    ).mockReturnValue(
                        mockCtx as unknown as CanvasRenderingContext2D,
                    );
                }
                return el;
            },
        );

        const { ctx, drawImage } = makeCtx();
        let observedAlpha = -1;
        drawImage.mockImplementationOnce(() => {
            observedAlpha = ctx.globalAlpha;
        });
        const blender = new DarkBlender(ctx, {
            background: "#17140f",
            foreground: "#e6ddcb",
        });
        blender.pageWidth = 800;
        blender.pageHeight = 1000;
        ctx.globalAlpha = 1;
        ctx.drawImage(
            { width: 1200, height: 900 } as HTMLCanvasElement,
            10,
            20,
            400,
            300,
        );

        // 仅创建 1 个 64x64 单例探测画布，未创建 scratchCanvas
        expect(created).toHaveLength(1);
        expect(created[0]!.width).toBe(64);
        expect(created[0]!.height).toBe(64);
        expect(putImageData).not.toHaveBeenCalled();
        expect(observedAlpha).toBeCloseTo(0.85, 4);
        expect(ctx.globalAlpha).toBe(1);
        blender.detach();
    });

    it("全 15 套纸色渲染模式正确分治，且零 Blender 模式间 applyPdfTheme 0ms 跳过 reset/update", () => {
        const expectedLight: PaperThemeChoice[] = [
            "paper",
            "sepia",
            "flexoki",
            "dawn",
            "jade",
            "snow",
        ];
        const expectedDark: PaperThemeChoice[] = [
            "dark",
            "onedark",
            "github",
            "mocha",
            "rose",
        ];
        expect(paperRenderMode(resolvePaper("none"))).toBe("none");
        expect(paperRenderMode(PAPER_THEMES.black)).toBe("css-invert");
        expect(
            paperRenderMode({ background: "#fafafa", foreground: "#111111" }),
        ).toBe("css-multiply");
        expect(
            paperRenderMode({ background: "#141414", foreground: "#eeeeee" }),
        ).toBe("dark-blend");
        for (const id of expectedLight) {
            expect(paperRenderMode(PAPER_THEMES[id]), id).toBe("css-multiply");
        }
        for (const id of expectedDark) {
            expect(paperRenderMode(PAPER_THEMES[id]), id).toBe("dark-blend");
        }

        const reset = vi.fn();
        const update = vi.fn();
        const onThemeChanged = vi.fn();
        const target = {
            document: { getPage: vi.fn() },
            viewer: {
                _pages: [{ reset }],
                update,
            },
            onThemeChanged,
        };

        // none -> sepia -> black -> none：零 Blender 模式间 0ms 跳过
        for (const choice of ["none", "sepia", "black", "none"] as const) {
            paperTheme.set(choice);
            applyPdfTheme(target);
        }
        expect(reset).not.toHaveBeenCalled();
        expect(update).not.toHaveBeenCalled();
        expect(onThemeChanged).not.toHaveBeenCalled();

        // none -> dark：跨 dark-blend 边界必须重置重绘
        paperTheme.set("dark");
        applyPdfTheme(target);
        expect(reset).toHaveBeenCalledTimes(1);
        expect(update).toHaveBeenCalledTimes(1);
        expect(onThemeChanged).toHaveBeenCalledTimes(1);

        // dark -> dark：同色板不重复重置
        applyPdfTheme(target);
        expect(reset).toHaveBeenCalledTimes(1);

        // dark -> onedark：暗色板变更必须重置重绘
        paperTheme.set("onedark");
        applyPdfTheme(target);
        expect(reset).toHaveBeenCalledTimes(2);
        expect(update).toHaveBeenCalledTimes(2);

        // onedark -> sepia：跨 dark-blend 边界必须重置并卸载 Blender
        paperTheme.set("sepia");
        applyPdfTheme(target);
        expect(reset).toHaveBeenCalledTimes(3);
        expect(update).toHaveBeenCalledTimes(3);

        // sepia -> black：再次回到零 Blender 模式间跳过
        paperTheme.set("black");
        applyPdfTheme(target);
        expect(reset).toHaveBeenCalledTimes(3);
        expect(update).toHaveBeenCalledTimes(3);
    });
});

describe("PdfSidebar 统一左浮层抽屉可访问性与关闭", () => {
    it("无 .pane-rail，仅暴露目录/缩略图标签，支持 Escape 与外部点击关闭", () => {
        const trigger = document.createElement("button");
        document.body.appendChild(trigger);
        const host = document.createElement("div");
        document.body.appendChild(host);
        const [open, setOpen] = createSignal(true);
        const dispose = render(
            () =>
                PdfSidebar({
                    get open() {
                        return open();
                    },
                    session: () => null,
                    triggerEl: () => trigger,
                    onClose: () => setOpen(false),
                }),
            host,
        );

        expect(host.querySelector(".pane-rail")).toBeNull();
        const tabs = host.querySelectorAll<HTMLButtonElement>(".side-tab");
        expect(tabs).toHaveLength(2);

        const aside = host.querySelector("aside.pane-side");
        expect(aside).not.toBeNull();
        expect(aside?.getAttribute("aria-label")).toBe(tabs[0]!.textContent);

        // Escape 收起并把焦点还给触发钮
        document.dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
        );
        expect(host.querySelector("aside.pane-side")).toBeNull();
        expect(document.activeElement).toBe(trigger);

        // 外部点击收起
        setOpen(true);
        expect(host.querySelector("aside.pane-side")).not.toBeNull();
        document.body.dispatchEvent(
            new PointerEvent("pointerdown", { bubbles: true }),
        );
        expect(host.querySelector("aside.pane-side")).toBeNull();

        // 点击触发钮本身不应被外部点击监听误拦截
        setOpen(true);
        trigger.dispatchEvent(
            new PointerEvent("pointerdown", { bubbles: true }),
        );
        expect(host.querySelector("aside.pane-side")).not.toBeNull();

        // 有顶层浮层或已先注册的 EscStack 消费 Escape 时，不得抢先关闭背后抽屉
        const overlay = document.createElement("div");
        overlay.className = "reader-pop cite-card";
        document.body.appendChild(overlay);
        overlay.dispatchEvent(
            new PointerEvent("pointerdown", { bubbles: true }),
        );
        document.dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
        );
        expect(host.querySelector("aside.pane-side")).not.toBeNull();
        overlay.remove();

        // 先挂载的冒泡 EscStack 拦截 Escape 时同样保持抽屉开启
        const escHandler = (e: KeyboardEvent) => {
            if (e.key === "Escape") {
                e.preventDefault();
                e.stopImmediatePropagation();
            }
        };
        document.addEventListener("keydown", escHandler);
        try {
            setOpen(false);
            setOpen(true);
            document.dispatchEvent(
                new KeyboardEvent("keydown", {
                    key: "Escape",
                    bubbles: true,
                    cancelable: true,
                }),
            );
            expect(host.querySelector("aside.pane-side")).not.toBeNull();
        } finally {
            document.removeEventListener("keydown", escHandler);
        }

        dispose();
    });

    it("侧栏宽度夹紧、拖拽缩放、键盘调整、双击复位与 localStorage 持久化", () => {
        localStorage.clear();
        const origInnerWidth = window.innerWidth;
        Object.defineProperty(window, "innerWidth", {
            configurable: true,
            value: 1200,
        });
        try {
            // 夹紧与缩略图宽度计算
            expect(clampSideWidth(120, 1200)).toBe(SIDE_WIDTH_MIN);
            expect(clampSideWidth(640, 1200)).toBe(SIDE_WIDTH_MAX);
            expect(clampSideWidth(600, 700)).toBe(420); // floor(700 * 0.6)
            expect(clampSideWidth(240, 300)).toBe(180); // narrow viewport: hi < 200
            expect(thumbWidthFor(240)).toBe(176);
            expect(thumbWidthFor(520)).toBe(360);
            expect(thumbWidthFor(200)).toBe(136);

            // 预存宽度在挂载时读取并按当前视口夹紧
            localStorage.setItem(SIDE_WIDTH_KEY, "380");
            const host = document.createElement("div");
            document.body.appendChild(host);
            const dispose = render(
                () =>
                    PdfSidebar({
                        open: true,
                        session: () => null,
                        onClose: () => {},
                    }),
                host,
            );

            const aside = host.querySelector<HTMLElement>("aside.pane-side")!;
            const resizer = host.querySelector<HTMLElement>(".side-resizer")!;
            expect(aside.style.width).toBe("380px");
            expect(resizer.getAttribute("role")).toBe("separator");
            expect(resizer.getAttribute("aria-valuenow")).toBe("380");

            // 指针拖拽（jsdom 无 PointerEvent 时回退 MouseEvent，此处使用 PointerEvent 模拟）
            vi.spyOn(aside, "getBoundingClientRect").mockReturnValue({
                width: 380,
                height: 600,
                top: 0,
                left: 0,
                right: 380,
                bottom: 600,
                x: 0,
                y: 0,
                toJSON: () => ({}),
            });
            resizer.dispatchEvent(
                new PointerEvent("pointerdown", {
                    bubbles: true,
                    button: 0,
                    clientX: 380,
                    pointerId: 1,
                }),
            );
            expect(resizer.classList.contains("dragging")).toBe(true);
            resizer.dispatchEvent(
                new PointerEvent("pointermove", {
                    bubbles: true,
                    clientX: 460,
                    pointerId: 1,
                }),
            );
            expect(aside.style.width).toBe("460px");
            resizer.dispatchEvent(
                new PointerEvent("pointermove", {
                    bubbles: true,
                    clientX: 900,
                    pointerId: 1,
                }),
            );
            expect(aside.style.width).toBe(`${SIDE_WIDTH_MAX}px`);
            resizer.dispatchEvent(
                new PointerEvent("pointerup", {
                    bubbles: true,
                    pointerId: 1,
                }),
            );
            expect(resizer.classList.contains("dragging")).toBe(false);
            expect(localStorage.getItem(SIDE_WIDTH_KEY)).toBe(
                String(SIDE_WIDTH_MAX),
            );

            // 键盘调整
            resizer.dispatchEvent(
                new KeyboardEvent("keydown", {
                    key: "ArrowLeft",
                    shiftKey: true,
                    bubbles: true,
                }),
            );
            expect(aside.style.width).toBe(`${SIDE_WIDTH_MAX - 40}px`);
            expect(localStorage.getItem(SIDE_WIDTH_KEY)).toBe(
                String(SIDE_WIDTH_MAX - 40),
            );

            resizer.dispatchEvent(
                new KeyboardEvent("keydown", {
                    key: "ArrowRight",
                    bubbles: true,
                }),
            );
            expect(aside.style.width).toBe(`${SIDE_WIDTH_MAX - 24}px`);

            // 双击复位到默认宽度 240px
            resizer.dispatchEvent(
                new MouseEvent("dblclick", { bubbles: true }),
            );
            expect(aside.style.width).toBe(`${SIDE_WIDTH_DEFAULT}px`);
            expect(localStorage.getItem(SIDE_WIDTH_KEY)).toBe(
                String(SIDE_WIDTH_DEFAULT),
            );

            // 视口缩窄时显示宽度随之夹紧，但不覆盖 localStorage 中的用户偏好
            const host2 = document.createElement("div");
            document.body.appendChild(host2);
            localStorage.setItem(SIDE_WIDTH_KEY, "460");
            const dispose2 = render(
                () =>
                    PdfSidebar({
                        open: true,
                        session: () => null,
                        onClose: () => {},
                    }),
                host2,
            );
            const aside2 = host2.querySelector<HTMLElement>("aside.pane-side")!;
            expect(aside2.style.width).toBe("460px");
            Object.defineProperty(window, "innerWidth", {
                configurable: true,
                value: 600,
            });
            window.dispatchEvent(new Event("resize"));
            expect(aside2.style.width).toBe("360px"); // floor(600 * 0.6)
            expect(localStorage.getItem(SIDE_WIDTH_KEY)).toBe("460");
            dispose2();

            // Home 键复位
            resizer.dispatchEvent(
                new KeyboardEvent("keydown", {
                    key: "ArrowRight",
                    bubbles: true,
                }),
            );
            resizer.dispatchEvent(
                new KeyboardEvent("keydown", {
                    key: "Home",
                    bubbles: true,
                }),
            );
            expect(aside.style.width).toBe(`${SIDE_WIDTH_DEFAULT}px`);

            dispose();
        } finally {
            Object.defineProperty(window, "innerWidth", {
                configurable: true,
                value: origInnerWidth,
            });
            localStorage.clear();
        }
    });
});
