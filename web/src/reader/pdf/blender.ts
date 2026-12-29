// DarkBlender —— 6 套暗纸色专用的 GPU-HWA 图元级改色器（仅拦截 fillStyle/strokeStyle/drawImage）。
// 主画布零 getImageData、零路径追踪钩子；色值映射经模块级 themeKey 共享 cache 命中单次 originalSet；
// 图片分类走模块级单例 64×64 CPU 探测画布（彩色照片直接透绘，2 色简图/白底扫描件复用 scratchCanvas 改色）。

interface LabTheme {
    background: string;
    foreground: string;
    invertImages?: boolean;
}

type Vec3 = [number, number, number];
type Mat3 = readonly [
    readonly [number, number, number],
    readonly [number, number, number],
    readonly [number, number, number],
];

const mul3x3 = (A: Mat3, B: Mat3): Mat3 => [
    [
        A[0][0] * B[0][0] + A[0][1] * B[1][0] + A[0][2] * B[2][0],
        A[0][0] * B[0][1] + A[0][1] * B[1][1] + A[0][2] * B[2][1],
        A[0][0] * B[0][2] + A[0][1] * B[1][2] + A[0][2] * B[2][2],
    ],
    [
        A[1][0] * B[0][0] + A[1][1] * B[1][0] + A[1][2] * B[2][0],
        A[1][0] * B[0][1] + A[1][1] * B[1][1] + A[1][2] * B[2][1],
        A[1][0] * B[0][2] + A[1][1] * B[1][2] + A[1][2] * B[2][2],
    ],
    [
        A[2][0] * B[0][0] + A[2][1] * B[1][0] + A[2][2] * B[2][0],
        A[2][0] * B[0][1] + A[2][1] * B[1][1] + A[2][2] * B[2][1],
        A[2][0] * B[0][2] + A[2][1] * B[1][2] + A[2][2] * B[2][2],
    ],
];

const mul3Vec = (M: Mat3, x: number, y: number, z: number): Vec3 => [
    M[0][0] * x + M[0][1] * y + M[0][2] * z,
    M[1][0] * x + M[1][1] * y + M[1][2] * z,
    M[2][0] * x + M[2][1] * y + M[2][2] * z,
];

const Matrices = {
    linSRGBtoXYZ: [
        [0.41239079926595934, 0.357584339383878, 0.1804807884018343],
        [0.21263900587151027, 0.715168678767756, 0.07219231536073371],
        [0.01933081871559182, 0.11919477979462598, 0.9505321522496607],
    ] as Mat3,
    XYZtoLinSRGB: [
        [3.2409699419045226, -1.537383177570094, -0.4986107602930034],
        [-0.9692436362808796, 1.8759675015077202, 0.04155505740717559],
        [0.05563007969699366, -0.20397695888897652, 1.0569715142428786],
    ] as Mat3,
    D65toD50: [
        [1.0479298208405488, 0.022946793341019088, -0.05019222954313557],
        [0.029627815688159344, 0.990434484573249, -0.01707382502938514],
        [-0.009243058152591178, 0.015055144896577895, 0.7518742899580008],
    ] as Mat3,
    D50toD65: [
        [0.9554734527042182, -0.023098536874261423, 0.0632593086610217],
        [-0.028369706963208136, 1.0099954580058226, 0.021041398966943008],
        [0.012314001688319899, -0.020507696433477912, 1.3303659366080753],
    ] as Mat3,
};

const sRGB = {
    toXYZ_M: mul3x3(Matrices.D65toD50, Matrices.linSRGBtoXYZ),
    fromXYZ_M: mul3x3(Matrices.XYZtoLinSRGB, Matrices.D50toD65),
    D50: [0.3457 / 0.3585, 1.0, (1.0 - 0.3457 - 0.3585) / 0.3585],
    EPS: 216 / 24389,
    EPS3: 24 / 116,
    KAPPA: 24389 / 27,
    toLab(rgb: number[]): number[] {
        return this.XYZtoLab(this.toXYZ(this.toLinear(rgb)));
    },
    toLinear(rgb: number[]): number[] {
        return rgb.map((val) => {
            const sign = val < 0 ? -1 : 1;
            const abs = Math.abs(val);
            if (abs < 0.04045) return val / 12.92;
            return sign * Math.pow((abs + 0.055) / 1.055, 2.4);
        });
    },
    toXYZ(lin: number[]): Vec3 {
        return mul3Vec(this.toXYZ_M, lin[0]!, lin[1]!, lin[2]!);
    },
    XYZtoLab(xyz: number[]): number[] {
        const f = xyz.map((v, i) => {
            const x = v / this.D50[i]!;
            return x > this.EPS ? Math.cbrt(x) : (this.KAPPA * x + 16) / 116;
        });
        return [116 * f[1]! - 16, 500 * (f[0]! - f[1]!), 200 * (f[1]! - f[2]!)];
    },
    fromLab(lab: number[]): number[] {
        return this.toGamma(this.fromXYZ(this.LabToXYZ(lab)));
    },
    LabToXYZ(lab: number[]): number[] {
        const f1 = (lab[0]! + 16) / 116;
        const f0 = lab[1]! / 500 + f1;
        const f2 = f1 - lab[2]! / 200;
        const xyz = [
            f0 > this.EPS3 ? f0 ** 3 : (116 * f0 - 16) / this.KAPPA,
            lab[0]! > 8
                ? Math.pow((lab[0]! + 16) / 116, 3)
                : lab[0]! / this.KAPPA,
            f2 > this.EPS3 ? f2 ** 3 : (116 * f2 - 16) / this.KAPPA,
        ];
        return xyz.map((v, i) => v * this.D50[i]!);
    },
    fromXYZ(xyz: number[]): Vec3 {
        return mul3Vec(this.fromXYZ_M, xyz[0]!, xyz[1]!, xyz[2]!);
    },
    toGamma(rgb: number[]): number[] {
        return rgb.map((val) => {
            const sign = val < 0 ? -1 : 1;
            const abs = Math.abs(val);
            if (abs > 0.0031308)
                return sign * (1.055 * Math.pow(abs, 1 / 2.4) - 0.055);
            return 12.92 * val;
        });
    },
    isLabInSRGBGamut(L: number, a: number, b: number): boolean {
        const f1 = (L + 16) / 116;
        const f0 = a / 500 + f1;
        const f2 = f1 - b / 200;
        const x =
            (f0 > this.EPS3 ? f0 * f0 * f0 : (116 * f0 - 16) / this.KAPPA) *
            this.D50[0]!;
        const y = (L > 8 ? f1 * f1 * f1 : L / this.KAPPA) * this.D50[1]!;
        const z =
            (f2 > this.EPS3 ? f2 * f2 * f2 : (116 * f2 - 16) / this.KAPPA) *
            this.D50[2]!;
        const M = this.fromXYZ_M;
        const lr = M[0][0] * x + M[0][1] * y + M[0][2] * z;
        const lg = M[1][0] * x + M[1][1] * y + M[1][2] * z;
        const lb = M[2][0] * x + M[2][1] * y + M[2][2] * z;
        return (
            lr >= -1e-4 &&
            lr <= 1 + 1e-4 &&
            lg >= -1e-4 &&
            lg <= 1 + 1e-4 &&
            lb >= -1e-4 &&
            lb <= 1 + 1e-4
        );
    },
};

class Color {
    private _rgb?: number[];
    private _lab?: number[];
    private _hex?: string;
    private _alpha?: number;

    constructor(rgb: number[]);
    constructor(coords: number[], space: "lab");
    constructor(str: string);
    constructor(a: number[] | string, space?: "lab") {
        if (Array.isArray(a)) {
            if (space === "lab") this._lab = a;
            else this._rgb = a;
        } else {
            const str = a.trim();
            if (str.startsWith("#")) {
                const exp =
                    str.length === 4
                        ? "#" + [...str.slice(1)].map((c) => c + c).join("")
                        : str;
                this._hex = exp;
                this._rgb = Color.parseHex(exp);
            } else if (str.startsWith("rgb(")) {
                this._rgb = Color.parseRGB(str);
            } else if (str.startsWith("rgba(")) {
                [this._rgb, this._alpha] = Color.parseRGBA(str);
            }
            this._rgb ??= [0, 0, 0];
        }
    }

    get hex(): string {
        this._hex ??= this.toHex();
        return this._hex;
    }
    get rgb(): number[] {
        this._rgb ??= sRGB.fromLab(this._lab!);
        return this._rgb;
    }
    get lab(): number[] {
        this._lab ??= sRGB.toLab(this._rgb!);
        return this._lab;
    }
    get lightness(): number {
        return this.lab[0]!;
    }
    get chroma(): number {
        const [, a, b] = this.lab;
        return Math.sqrt(a! ** 2 + b! ** 2);
    }
    get alpha(): number {
        return this._alpha ?? 1;
    }

    range(other: Color): (p: number) => Color {
        return (p) =>
            new Color(
                this.lab.map((s, i) => {
                    const e = other.lab[i]!;
                    if (isNaN(s)) return e;
                    if (isNaN(e)) return s;
                    return s + (e - s) * p;
                }),
                "lab",
            );
    }

    toHex(alpha = 1): string {
        let hex = this.rgb.map(Color.compToHex).join("");
        if (alpha !== 1 && !isNaN(alpha)) hex += Color.compToHex(alpha);
        return "#" + hex;
    }

    static parseHex(str: string): number[] {
        const out: number[] = [];
        for (const m of str.matchAll(/[a-f0-9]{2}/gi))
            out.push(parseInt(m[0], 16) / 255);
        return out.slice(0, 3);
    }
    static parseRGB(str: string): number[] {
        return Color.parseRGBA(str.replace("rgb", "rgba"))[0];
    }
    static parseRGBA(str: string): [number[], number] {
        const parts = str.slice(str.indexOf("(") + 1, -1).split(",");
        const alpha = parts.length > 3 ? parseFloat(parts[3]!) : 1;
        return [
            parts.slice(0, 3).map((c) => parseInt(c) / 255),
            isNaN(alpha) ? 1 : alpha,
        ];
    }
    static compToHex(c: number): string {
        return Math.round(Math.min(Math.max(c * 255, 0), 255))
            .toString(16)
            .padStart(2, "0");
    }
    static white = new Color([1, 1, 1]);
}

type SavedProp = {
    hadOwn: boolean;
    desc?: PropertyDescriptor;
};

const PROBE_SIZE = 64;
const MAX_SCRATCH_EDGE = 2048;
const STYLE_CACHE_LIMIT = 1024;
const THEME_CACHE_LIMIT = 16;
const OVERLAY_ALPHA = 0.85;
const FAST_COLOR_RE =
    /^(?:#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})|rgba?\([^)]+\))$/i;

const themeStyleCaches = new Map<string, Map<string, string>>();
let probeCanvas: HTMLCanvasElement | null = null;
let probeCtx: CanvasRenderingContext2D | null = null;

function styleCacheFor(themeKey: string): Map<string, string> {
    let cache = themeStyleCaches.get(themeKey);
    if (!cache) {
        if (themeStyleCaches.size >= THEME_CACHE_LIMIT) {
            themeStyleCaches.clear();
        }
        cache = new Map();
        themeStyleCaches.set(themeKey, cache);
    }
    return cache;
}

function getProbeContext(): {
    canvas: HTMLCanvasElement;
    ctx: CanvasRenderingContext2D;
} | null {
    if (typeof document === "undefined") return null;
    if (!probeCanvas) {
        probeCanvas = document.createElement("canvas");
        probeCanvas.width = PROBE_SIZE;
        probeCanvas.height = PROBE_SIZE;
        probeCtx = probeCanvas.getContext("2d", { willReadFrequently: true });
    }
    return probeCtx ? { canvas: probeCanvas, ctx: probeCtx } : null;
}

export function resetDarkBlenderPoolsForTest(): void {
    themeStyleCaches.clear();
    probeCanvas = null;
    probeCtx = null;
}

export class DarkBlender {
    pageWidth = 0;
    pageHeight = 0;

    private ctx: CanvasRenderingContext2D;
    private theme!: LabTheme;
    private styleCache!: Map<string, string>;
    private background!: Color;
    private foreground!: Color;
    private gradient!: (p: number) => Color;
    private dark = true;
    private forceInversion = false;
    private fullPageImageDetected = false;
    private detached = false;
    private aborted = false;
    private renderToken = 0;
    private scratchCanvas: HTMLCanvasElement | null = null;
    private scratchCtx: CanvasRenderingContext2D | null = null;

    private savedProps = new Map<string, SavedProp>();
    private origDrawImage: (...a: unknown[]) => void;

    constructor(ctx: CanvasRenderingContext2D, theme: LabTheme) {
        this.ctx = ctx;
        this.setTheme(theme);

        for (const prop of ["fillStyle", "strokeStyle", "drawImage"]) {
            const desc = Object.getOwnPropertyDescriptor(ctx, prop);
            this.savedProps.set(prop, { hadOwn: desc !== undefined, desc });
        }

        this.origDrawImage = ctx.drawImage.bind(ctx) as (
            ...a: unknown[]
        ) => void;

        this.interceptStyle(ctx, "fillStyle");
        this.interceptStyle(ctx, "strokeStyle");

        ctx.drawImage = ((...a: unknown[]) => {
            if (this.aborted) return;
            this.customDrawImage(a);
        }) as typeof ctx.drawImage;
    }

    /** 释放复用的离屏 scratch canvas 显存（仅在 detach 时调用，渲染间持续复用）。 */
    private releaseScratch() {
        if (this.scratchCanvas) {
            this.scratchCanvas.width = 0;
            this.scratchCanvas.height = 0;
        }
        this.scratchCanvas = null;
        this.scratchCtx = null;
    }

    /** 取消当前渲染令牌：置 aborted 短路 cancel→endDrawing 期间的同步 drawImage。 */
    abort(tok: number) {
        if (tok !== this.renderToken) return;
        this.aborted = true;
    }

    /** 每次 pg.render() 前复位单页渲染代次并返回令牌，复用 scratchCanvas。 */
    resetRender(): number {
        const tok = ++this.renderToken;
        this.aborted = false;
        this.fullPageImageDetected = false;
        this.forceInversion = !!this.theme.invertImages;
        return tok;
    }

    /** 主题换代：不重装拦截器，切换共享 styleCache 与色板。 */
    setTheme(theme: LabTheme) {
        this.theme = theme;
        const key = `${theme.background}|${theme.foreground}|${!!theme.invertImages}`;
        this.styleCache = styleCacheFor(key);
        this.background = new Color(theme.background);
        this.foreground = new Color(theme.foreground);
        this.gradient = this.background.range(this.foreground);
        this.dark = this.background.lightness < this.foreground.lightness;
        this.forceInversion = !!theme.invertImages;
        this.fullPageImageDetected = false;
    }

    /** 还原原始 fillStyle/strokeStyle 属性描述符与 drawImage。 */
    detach() {
        if (this.detached) return;
        this.detached = true;
        this.aborted = true;
        this.renderToken++;
        const target = this.ctx as unknown as Record<string, unknown>;
        for (const [prop, saved] of this.savedProps) {
            if (saved.hadOwn && saved.desc) {
                Object.defineProperty(this.ctx, prop, saved.desc);
            } else {
                delete target[prop];
            }
        }
        this.savedProps.clear();
        this.releaseScratch();
    }

    private interceptStyle(
        ctx: CanvasRenderingContext2D,
        prop: "fillStyle" | "strokeStyle",
    ) {
        let proto: object | null = ctx;
        let descriptor: PropertyDescriptor | undefined;
        while (proto && !descriptor) {
            descriptor = Object.getOwnPropertyDescriptor(proto, prop);
            if (!descriptor?.get || !descriptor?.set) {
                descriptor = undefined;
                proto = Object.getPrototypeOf(proto) as object | null;
            }
        }
        if (!descriptor?.get || !descriptor?.set) {
            let cur: string | CanvasGradient | CanvasPattern = "#000000";
            Object.defineProperty(ctx, prop, {
                get: () => cur,
                set: (v: string | CanvasGradient | CanvasPattern) => {
                    if (typeof v === "string") {
                        const hit = this.styleCache.get(v);
                        if (hit !== undefined) {
                            cur = hit;
                            return;
                        }
                        try {
                            cur = this.mapAndCacheStyle(v, v) ?? v;
                        } catch {
                            cur = v;
                        }
                        return;
                    }
                    cur = v;
                },
                configurable: true,
                enumerable: true,
            });
            return;
        }
        const originalGet = descriptor.get;
        const originalSet = descriptor.set;
        Object.defineProperty(ctx, prop, {
            get: () => originalGet.call(ctx),
            set: (v: string | CanvasGradient | CanvasPattern) => {
                if (typeof v === "string") {
                    const hit = this.styleCache.get(v);
                    if (hit !== undefined) {
                        originalSet.call(ctx, hit);
                        return;
                    }
                }
                originalSet.call(ctx, v);
                if (typeof v !== "string") return;
                try {
                    const cur = originalGet.call(ctx);
                    if (typeof cur !== "string") return;
                    const mapped = this.mapAndCacheStyle(v, cur);
                    if (mapped !== undefined) originalSet.call(ctx, mapped);
                } catch {
                    /* 改色异常不得中断 PDF.js executeOperatorList */
                }
            },
            configurable: true,
            enumerable: true,
        });
    }

    private mapAndCacheStyle(raw: string, normalized: string): string {
        let out = this.styleCache.get(normalized);
        if (out === undefined) {
            const c = new Color(normalized);
            out = this.calcStyle(c).toHex(c.alpha);
            if (this.styleCache.size < STYLE_CACHE_LIMIT) {
                this.styleCache.set(normalized, out);
            }
        }
        if (
            raw !== normalized &&
            FAST_COLOR_RE.test(raw) &&
            this.styleCache.size < STYLE_CACHE_LIMIT
        ) {
            this.styleCache.set(raw, out);
        }
        return out;
    }

    private calcStyle(color: Color): Color {
        if (color.chroma > 10) {
            if (this.dark) {
                return this.adjustColorForVisibility(this.background, color);
            }
            return color;
        }
        const whiteL = Color.white.lightness;
        return this.gradient(1 - color.lightness / whiteL);
    }

    private distinctColors(imageData: ImageData, cutoff: number): number {
        const { data } = imageData;
        const set = new Set<number>();
        for (let i = 0; i < data.length; i += 4) {
            if (data[i + 3]! < 32) continue;
            const key =
                (((data[i]! & 0xff) << 24) |
                    ((data[i + 1]! & 0xff) << 16) |
                    ((data[i + 2]! & 0xff) << 8) |
                    0xff) >>>
                0;
            set.add(key);
            if (set.size >= cutoff) return set.size;
        }
        return set.size;
    }

    private averageLightness(imageData: ImageData): number {
        const { data } = imageData;
        let sum = 0;
        for (let i = 0; i < data.length; i += 4) {
            let r = data[i]!;
            let g = data[i + 1]!;
            let b = data[i + 2]!;
            if (data[i + 3]! < 64) {
                r = 255;
                g = 255;
                b = 255;
            }
            sum += 2126 * r + 7152 * g + 722 * b;
        }
        return Math.round(sum / (data.length >> 2) / 10000);
    }

    private ensureScratch(
        targetW: number,
        targetH: number,
    ): { canvas: HTMLCanvasElement; ctx: CanvasRenderingContext2D } | null {
        if (!this.scratchCanvas) {
            this.scratchCanvas = document.createElement("canvas");
            this.scratchCtx = this.scratchCanvas.getContext("2d", {
                willReadFrequently: true,
            });
        }
        const offCanvas = this.scratchCanvas;
        const offCtx = this.scratchCtx;
        if (!offCtx) return null;
        if (offCanvas.width !== targetW || offCanvas.height !== targetH) {
            offCanvas.width = targetW;
            offCanvas.height = targetH;
        } else {
            offCtx.clearRect(0, 0, targetW, targetH);
        }
        return { canvas: offCanvas, ctx: offCtx };
    }

    private drawOverlay(args: unknown[], entirePage: boolean) {
        this.ctx.save();
        try {
            const op = this.ctx.globalCompositeOperation;
            if (!op || op === "source-over") {
                this.ctx.globalCompositeOperation = "source-over";
                if (!entirePage) this.ctx.globalAlpha *= OVERLAY_ALPHA;
            }
            this.origDrawImage(...args);
        } finally {
            this.ctx.restore();
        }
    }

    private customDrawImage(args: unknown[]) {
        if (this.aborted) return;
        let drew = false;
        try {
            const img = args[0] as CanvasImageSource | null;
            if (!img) {
                drew = true;
                this.origDrawImage(...args);
                return;
            }
            let sx: number, sy: number, sWidth: number, sHeight: number;
            let dx: number, dy: number, dWidth: number, dHeight: number;
            const iw =
                (img as HTMLImageElement).naturalWidth ||
                (img as HTMLCanvasElement).width ||
                0;
            const ih =
                (img as HTMLImageElement).naturalHeight ||
                (img as HTMLCanvasElement).height ||
                0;
            if (args.length === 3) {
                [dx, dy] = args.slice(1) as [number, number];
                sWidth = iw;
                sHeight = ih;
                [sx, sy, dWidth, dHeight] = [0, 0, sWidth, sHeight];
            } else if (args.length === 5) {
                [dx, dy, dWidth, dHeight] = args.slice(1) as [
                    number,
                    number,
                    number,
                    number,
                ];
                sWidth = iw;
                sHeight = ih;
                [sx, sy] = [0, 0];
            } else if (args.length === 9) {
                [sx, sy, sWidth, sHeight, dx, dy, dWidth, dHeight] = args.slice(
                    1,
                ) as number[] as [
                    number,
                    number,
                    number,
                    number,
                    number,
                    number,
                    number,
                    number,
                ];
            } else {
                drew = true;
                this.origDrawImage(...args);
                return;
            }

            if (
                !(sWidth > 0) ||
                !(sHeight > 0) ||
                dWidth === 0 ||
                dHeight === 0 ||
                !Number.isFinite(sx) ||
                !Number.isFinite(sy) ||
                !Number.isFinite(sWidth) ||
                !Number.isFinite(sHeight) ||
                !Number.isFinite(dx) ||
                !Number.isFinite(dy) ||
                !Number.isFinite(dWidth) ||
                !Number.isFinite(dHeight)
            ) {
                drew = true;
                this.origDrawImage(...args);
                return;
            }

            const m = this.ctx.getTransform();
            const x1 = m.a * dx + m.c * dy + m.e;
            const y1 = m.b * dx + m.d * dy + m.f;
            const x2 = m.a * (dx + dWidth) + m.c * dy + m.e;
            const y2 = m.b * (dx + dWidth) + m.d * dy + m.f;
            const x3 = m.a * dx + m.c * (dy + dHeight) + m.e;
            const y3 = m.b * dx + m.d * (dy + dHeight) + m.f;
            const x4 = m.a * (dx + dWidth) + m.c * (dy + dHeight) + m.e;
            const y4 = m.b * (dx + dWidth) + m.d * (dy + dHeight) + m.f;
            const width = Math.max(x1, x2, x3, x4) - Math.min(x1, x2, x3, x4);
            const height = Math.max(y1, y2, y3, y4) - Math.min(y1, y2, y3, y4);
            const pageArea =
                (this.pageWidth || this.ctx.canvas?.width || 0) *
                (this.pageHeight || this.ctx.canvas?.height || 0);
            const entirePage =
                pageArea > 0 &&
                Math.abs(pageArea - width * height) < pageArea * 0.25;

            let type: "invert" | "replace" | "overlay" = "overlay";
            if (this.forceInversion) {
                type = "invert";
            } else {
                const probe = getProbeContext();
                if (!probe) {
                    drew = true;
                    this.drawOverlay(args, entirePage);
                    return;
                }
                const pw = Math.min(
                    PROBE_SIZE,
                    Math.max(1, Math.round(sWidth)),
                );
                const ph = Math.min(
                    PROBE_SIZE,
                    Math.max(1, Math.round(sHeight)),
                );
                probe.ctx.clearRect(0, 0, pw, ph);
                probe.ctx.drawImage(img, sx, sy, sWidth, sHeight, 0, 0, pw, ph);
                if (this.aborted) return;
                const probeData = probe.ctx.getImageData(0, 0, pw, ph);

                if (entirePage) {
                    const lightness = this.averageLightness(probeData);
                    if (!this.fullPageImageDetected) {
                        this.fullPageImageDetected = true;
                        if (this.dark && lightness >= 150) {
                            type = "invert";
                            this.forceInversion = true;
                        }
                    }
                } else {
                    const colors = this.distinctColors(probeData, 3);
                    if (colors === 0) return;
                    if (colors <= 2) type = "replace";
                }
            }

            if (type === "overlay") {
                drew = true;
                this.drawOverlay(args, entirePage);
                return;
            }

            const devW = Math.hypot(m.a, m.b) * Math.abs(dWidth);
            const devH = Math.hypot(m.c, m.d) * Math.abs(dHeight);
            let targetW =
                devW > 0 && Number.isFinite(devW)
                    ? Math.min(sWidth, devW)
                    : sWidth;
            let targetH =
                devH > 0 && Number.isFinite(devH)
                    ? Math.min(sHeight, devH)
                    : sHeight;
            if (!(targetW > 0) || !(targetH > 0)) {
                targetW = sWidth;
                targetH = sHeight;
            }
            const maxEdge = Math.max(targetW, targetH);
            if (maxEdge > MAX_SCRATCH_EDGE) {
                const k = MAX_SCRATCH_EDGE / maxEdge;
                targetW *= k;
                targetH *= k;
            }
            targetW = Math.max(1, Math.round(targetW));
            targetH = Math.max(1, Math.round(targetH));

            const scratch = this.ensureScratch(targetW, targetH);
            if (!scratch) {
                drew = true;
                this.drawOverlay(args, entirePage);
                return;
            }
            const { canvas: offCanvas, ctx: offCtx } = scratch;
            offCtx.drawImage(
                img,
                sx,
                sy,
                sWidth,
                sHeight,
                0,
                0,
                offCanvas.width,
                offCanvas.height,
            );
            if (this.aborted) return;
            const imageData = offCtx.getImageData(
                0,
                0,
                offCanvas.width,
                offCanvas.height,
            );
            const data = imageData.data;
            const [bgR, bgG, bgB] = this.background.rgb.map((e) => e * 255);
            const [fgR, fgG, fgB] = this.foreground.rgb.map((e) => e * 255);

            if (type === "replace") {
                for (let i = 0; i < data.length; i += 4) {
                    const r = data[i]!;
                    const g = data[i + 1]!;
                    const b = data[i + 2]!;
                    const avg = (r + g + b) / 3;
                    if (
                        Math.abs(r - g) < 1 &&
                        Math.abs(r - b) < 1 &&
                        Math.abs(g - b) < 1
                    ) {
                        if (avg > 200) {
                            data[i] = bgR!;
                            data[i + 1] = bgG!;
                            data[i + 2] = bgB!;
                        } else if (avg < 50) {
                            data[i] = fgR!;
                            data[i + 1] = fgG!;
                            data[i + 2] = fgB!;
                        }
                    }
                }
            } else {
                for (let i = 0; i < data.length; i += 4) {
                    const invR = 255 - data[i]!;
                    const invG = 255 - data[i + 1]!;
                    const invB = 255 - data[i + 2]!;
                    const br =
                        (invR * 0.299 + invG * 0.587 + invB * 0.114) / 255;
                    const factor = (br - 0.5) * 2;
                    let oR = invR;
                    let oG = invG;
                    let oB = invB;
                    if (factor > 0) {
                        oR = invR + factor * (fgR! - invR);
                        oG = invG + factor * (fgG! - invG);
                        oB = invB + factor * (fgB! - invB);
                    } else if (factor < 0) {
                        const t = -factor;
                        oR = invR + t * (bgR! - invR);
                        oG = invG + t * (bgG! - invG);
                        oB = invB + t * (bgB! - invB);
                    }
                    data[i] = Math.min(255, Math.max(0, Math.round(oR)));
                    data[i + 1] = Math.min(255, Math.max(0, Math.round(oG)));
                    data[i + 2] = Math.min(255, Math.max(0, Math.round(oB)));
                }
            }
            offCtx.putImageData(imageData, 0, 0);
            drew = true;
            if (args.length === 3 || args.length === 5) {
                this.origDrawImage(offCanvas, dx, dy, dWidth, dHeight);
            } else {
                this.origDrawImage(
                    offCanvas,
                    0,
                    0,
                    offCanvas.width,
                    offCanvas.height,
                    dx,
                    dy,
                    dWidth,
                    dHeight,
                );
            }
        } catch {
            if (!drew && !this.aborted) {
                try {
                    this.origDrawImage(...args);
                } catch {
                    /* noop */
                }
            }
        }
    }

    /** 保持 Lab 色相角，对超出 [0, 1] sRGB 色域的颜色标量二分收敛彩度，避免硬裁切偏色与循环分配。 */
    private static gamutMapLab(L: number, hue: number, chroma: number): Color {
        const cos = Math.cos(hue);
        const sin = Math.sin(hue);
        if (sRGB.isLabInSRGBGamut(L, cos * chroma, sin * chroma)) {
            return new Color([L, cos * chroma, sin * chroma], "lab");
        }
        let lo = 0;
        let hi = chroma;
        for (let i = 0; i < 16; i++) {
            const mid = (lo + hi) * 0.5;
            if (sRGB.isLabInSRGBGamut(L, cos * mid, sin * mid)) lo = mid;
            else hi = mid;
        }
        return new Color([L, cos * lo, sin * lo], "lab");
    }

    private adjustColorForVisibility(bg: Color, fg: Color): Color {
        const [, origA, origB] = fg.lab;
        const origChroma = Math.sqrt(origA! ** 2 + origB! ** 2);
        const hue = origChroma > 0 ? Math.atan2(origB!, origA!) : 0;
        // 暗纸面上的浅色底纹/表格填充（L > 85）按相对亮度增量压暗，保留色阶且不低于背景。
        if (bg.lightness < 50 && fg.lightness > 85) {
            const targetL = bg.lightness + 6 + (100 - fg.lightness) * 0.4;
            const targetChroma = Math.min(origChroma * 0.6, 16);
            return DarkBlender.gamutMapLab(targetL, hue, targetChroma);
        }
        const targetL =
            bg.lightness < 50
                ? 50 + (100 - bg.lightness) * 0.3
                : 25 + bg.lightness * 0.3;
        const targetChroma = Math.max(origChroma * 1.2, 20);
        return DarkBlender.gamutMapLab(targetL, hue, targetChroma);
    }
}

export type { LabTheme as PdfPageTheme };
