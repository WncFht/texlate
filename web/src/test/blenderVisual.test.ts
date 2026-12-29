// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { createSignal } from "solid-js";
import { render } from "solid-js/web";

vi.mock("pdfjs-dist", () => ({
    AnnotationEditorType: { NONE: 0, HIGHLIGHT: 9 },
}));

import { Blender } from "../reader/pdf/blender";
import { PdfSidebar } from "../reader/panes/PdfChrome";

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
    const ctx: Record<string, unknown> = {
        canvas: { width: 800, height: 1000 },
        globalAlpha: 1,
        globalCompositeOperation: "source-over",
        lineWidth: 1,
        save: vi.fn(),
        restore: vi.fn(),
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
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe("Blender gamut mapping and transparent image handling", () => {
    it("暗纸面浅色底纹（L > 85）平滑压暗而非拉到 L≈78", () => {
        const { ctx, getFill } = makeCtx();
        const blender = new Blender(ctx, {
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
        const blender = new Blender(ctx, {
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
        const blender = new Blender(ctx, {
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
        const blender = new Blender(ctx, {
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
        const blender = new Blender(ctx, {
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
        overlay.className = "cite-card";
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
});
