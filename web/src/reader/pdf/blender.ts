// Blender —— PDF 暗色渲染的图元级改色器（拦截 Canvas2D 绘制与样式写入）。
// 追踪 fill/fillRect/drawImage 的变换后 bgRects，仅在命中背景块时做 1×1 像素采样（4px 量化缓存，绘制即失效）；
// 提供 resetRender() 隔离单页绘制态，以及 detach() 完整还原原始属性描述符与方法。

interface LabTheme {
    background: string;
    foreground: string;
    invertImages?: boolean;
}

interface BBox {
    minX: number;
    minY: number;
    maxX: number;
    maxY: number;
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
        // 线性 sRGB 与 gamma sRGB 在 [0, 1] 边界严格单调等价，免做幂运算与数组分配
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

    deltaE(other: Color): number {
        return Math.sqrt(
            this.lab.reduce(
                (acc, c, i) =>
                    isNaN(c) || isNaN(other.lab[i]!)
                        ? acc
                        : acc + (other.lab[i]! - c) ** 2,
                0,
            ),
        );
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

const UNKNOWN_SAMPLE_MISS_LIMIT = 64;
const COLOR_CACHE_LIMIT = 512;
const UNKNOWN_FILL_LIGHTNESS_LIMIT = 32;

export class Blender {
    pageWidth = 0;
    pageHeight = 0;

    private ctx: CanvasRenderingContext2D;
    private theme!: LabTheme;
    private styleCache = new Map<string, string>();
    private colorCache = new Map<string, Color>();
    private pixelCache = new Map<number, Color>();
    private bgRects: BBox[] = [];
    private pathBounds: BBox | null = null;
    private hasUnknownFill = false;
    private unknownFillLs: number[] = [];
    private unknownSampleMisses = 0;
    private background!: Color;
    private backgroundHex = "";
    private foreground!: Color;
    private foregroundHex = "";
    private gradient!: (p: number) => Color;
    private dark = false;
    private forceInversion = false;
    private fullPageImageDetected = false;
    private detached = false;
    private aborted = false;
    private renderToken = 0;
    private scratchCanvas: HTMLCanvasElement | null = null;
    private scratchCtx: CanvasRenderingContext2D | null = null;

    private savedProps = new Map<string, SavedProp>();
    private origFill: (...a: unknown[]) => void;
    private origFillRect: CanvasRenderingContext2D["fillRect"];
    private origStroke: (...a: unknown[]) => void;
    private origStrokeRect: CanvasRenderingContext2D["strokeRect"];
    private origFillText: CanvasRenderingContext2D["fillText"];
    private origDrawImage: (...a: unknown[]) => void;
    private origBeginPath: CanvasRenderingContext2D["beginPath"];
    private origMoveTo: CanvasRenderingContext2D["moveTo"];
    private origLineTo: CanvasRenderingContext2D["lineTo"];
    private origRect: CanvasRenderingContext2D["rect"];
    private origBezierCurveTo: CanvasRenderingContext2D["bezierCurveTo"];
    private origQuadraticCurveTo: CanvasRenderingContext2D["quadraticCurveTo"];
    private origArc: CanvasRenderingContext2D["arc"];
    private origFillStyle: (v: string | CanvasGradient | CanvasPattern) => void;

    constructor(ctx: CanvasRenderingContext2D, theme: LabTheme) {
        this.ctx = ctx;
        this.setTheme(theme);

        // 保存原始属性描述符供 detach() 完整还原
        for (const prop of [
            "fillStyle",
            "strokeStyle",
            "fill",
            "fillRect",
            "stroke",
            "strokeRect",
            "fillText",
            "drawImage",
            "beginPath",
            "moveTo",
            "lineTo",
            "rect",
            "bezierCurveTo",
            "quadraticCurveTo",
            "arc",
        ]) {
            const desc = Object.getOwnPropertyDescriptor(ctx, prop);
            this.savedProps.set(prop, { hadOwn: desc !== undefined, desc });
        }

        this.origFill = ctx.fill.bind(ctx) as (...a: unknown[]) => void;
        this.origFillRect = ctx.fillRect.bind(ctx);
        this.origStroke = ctx.stroke.bind(ctx) as (...a: unknown[]) => void;
        this.origStrokeRect = ctx.strokeRect.bind(ctx);
        this.origFillText = ctx.fillText.bind(ctx);
        this.origDrawImage = ctx.drawImage.bind(ctx) as (
            ...a: unknown[]
        ) => void;
        this.origBeginPath = ctx.beginPath.bind(ctx);
        this.origMoveTo = ctx.moveTo.bind(ctx);
        this.origLineTo = ctx.lineTo.bind(ctx);
        this.origRect = ctx.rect.bind(ctx);
        this.origBezierCurveTo = ctx.bezierCurveTo.bind(ctx);
        this.origQuadraticCurveTo = ctx.quadraticCurveTo.bind(ctx);
        this.origArc = ctx.arc.bind(ctx);

        this.origFillStyle = this.interceptStyle(ctx, "fillStyle");
        this.interceptStyle(ctx, "strokeStyle");

        // 路径包络追踪（在调用点按当前 CTM 投影进设备坐标）；所有钩子仅包裹改色逻辑，绝不抛错中断 PDF.js
        ctx.beginPath = () => {
            this.pathBounds = null;
            this.origBeginPath();
        };
        ctx.moveTo = (x: number, y: number) => {
            try {
                this.expandPathPoint(x, y);
            } catch {
                /* noop */
            }
            this.origMoveTo(x, y);
        };
        ctx.lineTo = (x: number, y: number) => {
            try {
                this.expandPathPoint(x, y);
            } catch {
                /* noop */
            }
            this.origLineTo(x, y);
        };
        ctx.rect = (x: number, y: number, w: number, h: number) => {
            try {
                this.expandPathRect(x, y, w, h);
            } catch {
                /* noop */
            }
            this.origRect(x, y, w, h);
        };
        ctx.bezierCurveTo = (
            cp1x: number,
            cp1y: number,
            cp2x: number,
            cp2y: number,
            x: number,
            y: number,
        ) => {
            try {
                const m = ctx.getTransform();
                this.expandPathPointWith(m, cp1x, cp1y);
                this.expandPathPointWith(m, cp2x, cp2y);
                this.expandPathPointWith(m, x, y);
            } catch {
                /* noop */
            }
            this.origBezierCurveTo(cp1x, cp1y, cp2x, cp2y, x, y);
        };
        ctx.quadraticCurveTo = (
            cpx: number,
            cpy: number,
            x: number,
            y: number,
        ) => {
            try {
                const m = ctx.getTransform();
                this.expandPathPointWith(m, cpx, cpy);
                this.expandPathPointWith(m, x, y);
            } catch {
                /* noop */
            }
            this.origQuadraticCurveTo(cpx, cpy, x, y);
        };
        ctx.arc = (
            x: number,
            y: number,
            r: number,
            s: number,
            e: number,
            ccw?: boolean,
        ) => {
            try {
                this.expandPathRect(x - r, y - r, r * 2, r * 2);
            } catch {
                /* noop */
            }
            this.origArc(x, y, r, s, e, ccw);
        };

        ctx.fill = ((...a: unknown[]) => {
            this.origFill(...a);
            try {
                const first = a[0];
                if (
                    (typeof Path2D !== "undefined" &&
                        first instanceof Path2D) ||
                    (first != null && typeof first === "object")
                ) {
                    this.recordUnknownFill();
                } else {
                    if (this.pixelCache.size > 0) this.pixelCache.clear();
                    if (this.pathBounds) {
                        this.recordBgRect(this.pathBounds);
                    }
                }
            } catch {
                /* noop */
            }
        }) as typeof ctx.fill;

        ctx.fillRect = (x: number, y: number, w: number, h: number) => {
            this.origFillRect(x, y, w, h);
            try {
                if (this.pixelCache.size > 0) this.pixelCache.clear();
                this.recordBgRect(this.rectBBox(x, y, w, h));
            } catch {
                /* noop */
            }
        };
        ctx.stroke = ((...a: unknown[]) => {
            this.origStroke(...a);
            try {
                if (
                    this.pixelCache.size > 0 &&
                    this.effectiveLineWidth() >= 2
                ) {
                    this.pixelCache.clear();
                }
            } catch {
                /* noop */
            }
        }) as typeof ctx.stroke;
        ctx.strokeRect = (x: number, y: number, w: number, h: number) => {
            this.origStrokeRect(x, y, w, h);
            try {
                if (
                    this.pixelCache.size > 0 &&
                    this.effectiveLineWidth() >= 2
                ) {
                    this.pixelCache.clear();
                }
            } catch {
                /* noop */
            }
        };
        ctx.fillText = (
            text: string,
            x: number,
            y: number,
            maxWidth?: number,
        ) => {
            if (
                this.aborted ||
                (!this.hasUnknownFill &&
                    this.unknownFillLs.length === 0 &&
                    this.bgRects.length === 0) ||
                typeof ctx.fillStyle !== "string"
            ) {
                return this.origFillText(text, x, y, maxWidth);
            }
            const style = ctx.fillStyle;
            let mapped: string | null = null;
            try {
                mapped = this.resolveTextFillOverride(text, x, y, style);
            } catch {
                return this.origFillText(text, x, y, maxWidth);
            }
            if (mapped == null) {
                return this.origFillText(text, x, y, maxWidth);
            }
            this.origFillStyle(mapped);
            try {
                this.origFillText(text, x, y, maxWidth);
            } finally {
                this.origFillStyle(style);
            }
        };
        ctx.drawImage = ((...a: unknown[]) => {
            if (this.aborted) return;
            this.customDrawImage(a);
        }) as typeof ctx.drawImage;
    }

    /** 释放复用的离屏 scratch canvas GPU 显存 */
    private releaseScratch(drop = false) {
        if (this.scratchCanvas) {
            this.scratchCanvas.width = 0;
            this.scratchCanvas.height = 0;
        }
        if (drop) {
            this.scratchCanvas = null;
            this.scratchCtx = null;
        }
    }

    /** 仅当令牌仍匹配当前渲染代次时释放 scratch canvas（防并发重渲误释放） */
    releaseScratchIf(tok: number) {
        if (tok === this.renderToken) this.releaseScratch(false);
    }

    /** 取消当前渲染令牌：置 aborted 标志并立即释放 scratch canvas，阻止 cancel→endDrawing 期间同步像素循环 */
    abort(tok: number) {
        if (tok !== this.renderToken) return;
        this.aborted = true;
        this.releaseScratch(false);
    }

    /** 每次 pg.render() 前复位单页绘制态并返回渲染令牌 */
    resetRender(): number {
        const tok = ++this.renderToken;
        this.aborted = false;
        this.bgRects.length = 0;
        this.pathBounds = null;
        this.hasUnknownFill = false;
        this.unknownFillLs.length = 0;
        this.unknownSampleMisses = 0;
        this.pixelCache.clear();
        this.fullPageImageDetected = false;
        this.forceInversion = !!this.theme.invertImages;
        this.releaseScratch(false);
        return tok;
    }

    /** 主题换代：不重装拦截器，只换色板 */
    setTheme(theme: LabTheme) {
        this.theme = theme;
        this.background = new Color(theme.background);
        this.backgroundHex = this.background.hex.toLowerCase();
        this.foreground = new Color(theme.foreground);
        this.foregroundHex = this.foreground.hex.toLowerCase();
        this.gradient = this.background.range(this.foreground);
        this.dark = this.background.lightness < this.foreground.lightness;
        this.forceInversion = !!theme.invertImages;
        this.fullPageImageDetected = false;
        this.styleCache.clear();
        this.pixelCache.clear();
    }

    /** 还原原始 fillStyle/strokeStyle 属性描述符与被拦截的 canvas 方法。 */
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
        this.styleCache.clear();
        this.colorCache.clear();
        this.pixelCache.clear();
        this.bgRects.length = 0;
        this.pathBounds = null;
        this.hasUnknownFill = false;
        this.unknownFillLs.length = 0;
        this.unknownSampleMisses = 0;
        this.releaseScratch(true);
    }

    private effectiveLineWidth(): number {
        const lw = this.ctx.lineWidth;
        if (!Number.isFinite(lw) || !(lw > 0)) return 0;
        const m = this.ctx.getTransform();
        const scale = Math.max(Math.hypot(m.a, m.b), Math.hypot(m.c, m.d));
        return scale > 0 ? lw * scale : lw;
    }

    private parseColor(style: string): Color {
        const norm = style.trim().toLowerCase();
        const hit = this.colorCache.get(norm);
        if (hit) return hit;
        const c = new Color(norm);
        if (this.colorCache.size >= COLOR_CACHE_LIMIT) {
            this.colorCache.clear();
        }
        this.colorCache.set(norm, c);
        return c;
    }

    private isOpaqueColorCloseTo(hex: string, target: Color): boolean {
        const fs = this.ctx.fillStyle;
        if (typeof fs !== "string") return false;
        const norm = fs.trim().toLowerCase();
        if (norm === hex) return true;
        if (norm.startsWith("#") && norm.length === 9) return false;
        const c = this.parseColor(norm);
        if (c.alpha < 0.99) return false;
        return c.deltaE(target) <= 2.3;
    }

    private isPageBgFill(): boolean {
        return this.isOpaqueColorCloseTo(this.backgroundHex, this.background);
    }

    private isPageFgFill(): boolean {
        return this.isOpaqueColorCloseTo(this.foregroundHex, this.foreground);
    }

    private hasUnknownFillConflict(textL: number): boolean {
        if (this.hasUnknownFill) return true;
        for (let i = 0; i < this.unknownFillLs.length; i++) {
            if (Math.abs(textL - this.unknownFillLs[i]!) < 30) return true;
        }
        return false;
    }

    private recordUnknownFill() {
        const fs = this.ctx.fillStyle;
        if (typeof fs !== "string") {
            // 渐变/图案无法静态推断亮度，保留未知回退并重置采样预算
            if (this.pixelCache.size > 0) this.pixelCache.clear();
            this.hasUnknownFill = true;
            this.unknownSampleMisses = 0;
            return;
        }
        const isBg = this.isPageBgFill();
        if (
            isBg &&
            this.bgRects.length === 0 &&
            !this.hasUnknownFill &&
            this.unknownFillLs.length === 0
        ) {
            // 纯白纸清屏（Path2D）不污染未知填充状态
            return;
        }
        if (this.pixelCache.size > 0) this.pixelCache.clear();
        if (isBg || this.isPageFgFill()) {
            // 页面底色与纯前景（分数线/标点/黑线等）不触发全局逐字像素采样
            return;
        }
        const l = Math.round(this.parseColor(fs).lightness);
        if (
            this.unknownFillLs.length < UNKNOWN_FILL_LIGHTNESS_LIMIT &&
            !this.unknownFillLs.includes(l)
        ) {
            this.unknownFillLs.push(l);
        } else if (this.unknownFillLs.length >= UNKNOWN_FILL_LIGHTNESS_LIMIT) {
            this.hasUnknownFill = true;
        }
        this.unknownSampleMisses = 0;
    }

    private pushBgRect(box: BBox) {
        if (this.hasUnknownFill) return;
        if (this.bgRects.length >= 512) {
            this.bgRects.length = 0;
            this.hasUnknownFill = true;
            this.unknownSampleMisses = 0;
            return;
        }
        this.bgRects.push(box);
    }

    private recordBgRect(box: BBox) {
        // 尚无任何非底色块时，纯页面底色（白纸映射为 background）清屏不入 bgRects，
        // 避免纯正文页触发像素采样；一旦画过彩色底纹/图片，则保留后续覆盖记录。
        if (
            this.bgRects.length === 0 &&
            !this.hasUnknownFill &&
            this.unknownFillLs.length === 0 &&
            this.isPageBgFill()
        )
            return;
        this.pushBgRect(box);
    }

    private transformPt(x: number, y: number): { x: number; y: number } {
        const m = this.ctx.getTransform();
        return { x: m.a * x + m.c * y + m.e, y: m.b * x + m.d * y + m.f };
    }

    private expandPathPointWith(m: DOMMatrixReadOnly, x: number, y: number) {
        const px = m.a * x + m.c * y + m.e;
        const py = m.b * x + m.d * y + m.f;
        if (!Number.isFinite(px) || !Number.isFinite(py)) return;
        if (!this.pathBounds) {
            this.pathBounds = {
                minX: px,
                minY: py,
                maxX: px,
                maxY: py,
            };
        } else {
            if (px < this.pathBounds.minX) this.pathBounds.minX = px;
            if (py < this.pathBounds.minY) this.pathBounds.minY = py;
            if (px > this.pathBounds.maxX) this.pathBounds.maxX = px;
            if (py > this.pathBounds.maxY) this.pathBounds.maxY = py;
        }
    }

    private expandPathPoint(x: number, y: number) {
        this.expandPathPointWith(this.ctx.getTransform(), x, y);
    }

    private expandPathRect(x: number, y: number, w: number, h: number) {
        const m = this.ctx.getTransform();
        this.expandPathPointWith(m, x, y);
        this.expandPathPointWith(m, x + w, y);
        this.expandPathPointWith(m, x, y + h);
        this.expandPathPointWith(m, x + w, y + h);
    }

    private rectBBox(x: number, y: number, w: number, h: number): BBox {
        const m = this.ctx.getTransform();
        const x1 = m.a * x + m.c * y + m.e;
        const y1 = m.b * x + m.d * y + m.f;
        const x2 = m.a * (x + w) + m.c * y + m.e;
        const y2 = m.b * (x + w) + m.d * y + m.f;
        const x3 = m.a * x + m.c * (y + h) + m.e;
        const y3 = m.b * x + m.d * (y + h) + m.f;
        const x4 = m.a * (x + w) + m.c * (y + h) + m.e;
        const y4 = m.b * (x + w) + m.d * (y + h) + m.f;
        return {
            minX: Math.min(x1, x2, x3, x4),
            minY: Math.min(y1, y2, y3, y4),
            maxX: Math.max(x1, x2, x3, x4),
            maxY: Math.max(y1, y2, y3, y4),
        };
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
                    try {
                        const mapped = this.getCanvasStyle(v);
                        cur = mapped ?? v;
                    } catch {
                        cur = v;
                    }
                },
                configurable: true,
                enumerable: true,
            });
            return (v: string | CanvasGradient | CanvasPattern) => {
                cur = v;
            };
        }
        const originalGet = descriptor.get;
        const originalSet = descriptor.set;
        Object.defineProperty(ctx, prop, {
            get: () => originalGet.call(ctx),
            set: (v: string | CanvasGradient | CanvasPattern) => {
                originalSet.call(ctx, v);
                try {
                    const cur = originalGet.call(ctx) as
                        string | CanvasGradient | CanvasPattern;
                    const mapped = this.getCanvasStyle(cur);
                    if (mapped !== undefined) originalSet.call(ctx, mapped);
                } catch {
                    /* 改色异常不得中断 PDF.js executeOperatorList */
                }
            },
            configurable: true,
            enumerable: true,
        });
        return (v: string | CanvasGradient | CanvasPattern) => {
            originalSet.call(ctx, v);
        };
    }

    private hitsKnownBgRect(x: number, y: number): boolean {
        for (let i = this.bgRects.length - 1; i >= 0; i--) {
            const b = this.bgRects[i]!;
            if (x >= b.minX && x <= b.maxX && y >= b.minY && y <= b.maxY)
                return true;
        }
        return false;
    }

    private resolveTextFillOverride(
        text: string,
        tx: number,
        ty: number,
        style: string,
    ): string | null {
        if (this.aborted) return null;
        const hasKnownRects = this.bgRects.length > 0;
        let canProbeUnknown =
            (this.hasUnknownFill || this.unknownFillLs.length > 0) &&
            this.unknownSampleMisses < UNKNOWN_SAMPLE_MISS_LIMIT;
        if (canProbeUnknown && !this.hasUnknownFill) {
            canProbeUnknown = this.hasUnknownFillConflict(
                this.parseColor(style).lightness,
            );
        }
        if (!hasKnownRects && !canProbeUnknown) return null;

        const mtr = this.ctx.measureText(text);
        const dx = mtr.width / 2;
        const dy =
            ((mtr.actualBoundingBoxAscent ?? 0) -
                (mtr.actualBoundingBoxDescent ?? 0)) /
            2;
        const { x, y } = this.transformPt(tx + dx, ty - dy);
        const hitKnown = hasKnownRects && this.hitsKnownBgRect(x, y);
        if (!hitKnown && !canProbeUnknown) return null;

        const bg = this.samplePixel(x, y, !hitKnown);
        if (!bg) return null;
        const mapped = this.getCanvasStyle(style, bg);
        return mapped !== undefined && mapped !== style ? mapped : null;
    }

    private samplePixel(
        x: number,
        y: number,
        isSpeculative = false,
    ): Color | null {
        if (this.aborted) return null;
        const xi = Math.round(x);
        const yi = Math.round(y);
        const cw = this.ctx.canvas?.width ?? 0;
        const ch = this.ctx.canvas?.height ?? 0;
        if (
            !Number.isFinite(xi) ||
            !Number.isFinite(yi) ||
            cw <= 0 ||
            ch <= 0 ||
            xi < 0 ||
            yi < 0 ||
            xi >= cw ||
            yi >= ch
        ) {
            return null;
        }
        const qx = xi >> 2;
        const qy = yi >> 2;
        const key = (qx << 16) ^ qy;
        const hit = this.pixelCache.get(key);
        if (hit) return hit;
        // 仅回读 1×1 像素（4 字节），避免全页 GPU 回读抖动
        const d = this.ctx.getImageData(xi, yi, 1, 1).data;
        const c = new Color([d[0]! / 255, d[1]! / 255, d[2]! / 255]);
        this.pixelCache.set(key, c);
        if (isSpeculative) {
            if (this.background.deltaE(c) <= 2.3) {
                this.unknownSampleMisses++;
            } else {
                this.unknownSampleMisses = 0;
            }
        }
        return c;
    }

    private getCanvasStyle(
        style: string | CanvasGradient | CanvasPattern,
        bg?: Color,
    ): string | undefined {
        if (typeof style !== "string") return;
        const key = `${style}\0${bg?.hex ?? ""}`;
        let out = this.styleCache.get(key);
        if (out === undefined) {
            const c = new Color(style);
            const mapped = bg ? this.getTextStyle(c, bg) : this.calcStyle(c);
            out = mapped.toHex(c.alpha);
            this.styleCache.set(key, out);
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

    private getTextStyle(color: Color, textBg: Color, minContrast = 30): Color {
        const diffL = (c: Color) => Math.abs(c.lightness - textBg.lightness);
        if (
            this.background.deltaE(textBg) > 2.3 &&
            diffL(color) < minContrast
        ) {
            return [color, this.background, this.foreground].reduce(
                (best, c) => (diffL(c) > diffL(best) ? c : best),
            );
        }
        return color;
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

    private neutralRatio(
        imageData: ImageData,
        deviation = 12,
        step = 16,
    ): number {
        const { data } = imageData;
        let neutral = 0;
        let total = 0;
        for (let i = 0; i < data.length; i += 4 * step) {
            if (data[i + 3]! < 32) continue;
            total++;
            if (this.isNeutral(data[i]!, data[i + 1]!, data[i + 2]!, deviation))
                neutral++;
        }
        return total ? neutral / total : 0;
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

    private customDrawImage(args: unknown[]) {
        if (this.aborted) return;
        let drew = false;
        try {
            if (this.pixelCache.size > 0) this.pixelCache.clear();
            const img = args[0] as CanvasImageSource | null;
            if (!img) {
                drew = true;
                this.origDrawImage(...args);
                return;
            }
            const [bgR, bgG, bgB] = this.background.rgb.map((e) => e * 255);
            const [fgR, fgG, fgB] = this.foreground.rgb.map((e) => e * 255);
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

            // 尺寸守卫：0/负/非有限坐标或尺寸直接透传，避免 offCanvas/getImageData 抛 IndexSizeError；
            // dWidth/dHeight 为 0 时绘制不可见，跳过 scratch 分配与像素回读。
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

            const box = this.rectBBox(dx, dy, dWidth, dHeight);
            this.pushBgRect(box);

            const pageWidth = this.pageWidth || this.ctx.canvas?.width || 0;
            const pageHeight = this.pageHeight || this.ctx.canvas?.height || 0;
            const pageArea = pageWidth * pageHeight;
            const width = box.maxX - box.minX;
            const height = box.maxY - box.minY;
            const entirePage =
                pageArea > 0 &&
                Math.abs(pageArea - width * height) < pageArea * 0.25;

            // 按当前 CTM 列范数计算实际设备像素（兼容 HiDPI/缩放/旋转），
            // 不超过源图尺寸（不放大）并将最长边封顶 2048px 以控显存与回读耗时。
            const MAX_SCRATCH_EDGE = 2048;
            const m = this.ctx.getTransform();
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
            if (!this.scratchCanvas) {
                this.scratchCanvas = document.createElement("canvas");
                this.scratchCtx = this.scratchCanvas.getContext("2d", {
                    willReadFrequently: true,
                });
            }
            const offCanvas = this.scratchCanvas;
            const offCtx = this.scratchCtx;
            if (!offCtx) {
                drew = true;
                this.origDrawImage(...args);
                return;
            }
            if (offCanvas.width !== targetW || offCanvas.height !== targetH) {
                offCanvas.width = targetW;
                offCanvas.height = targetH;
            } else {
                offCtx.clearRect(0, 0, targetW, targetH);
            }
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

            let type: "gradient" | "invert" | "replace" | "overlay" = "overlay";
            if (this.forceInversion) {
                type = "invert";
            } else if (entirePage) {
                const lightness = this.averageLightness(imageData);
                if (!this.fullPageImageDetected) {
                    this.fullPageImageDetected = true;
                    if (this.dark && lightness >= 150) {
                        type = "invert";
                        this.forceInversion = true;
                    }
                }
                if (
                    !this.dark &&
                    lightness >= 150 &&
                    this.neutralRatio(imageData) >= 0.9
                ) {
                    type = "gradient";
                }
            } else {
                const colors = this.distinctColors(imageData, 3);
                if (colors === 0) return;
                if (colors <= 2) type = "replace";
            }

            const data = imageData.data;
            const drawBack = () => {
                if (args.length === 3 || args.length === 5)
                    this.origDrawImage(offCanvas, dx, dy, dWidth, dHeight);
                else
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
            };

            if (type === "gradient") {
                for (let i = 0; i < data.length; i += 4) {
                    if (!data[i + 3]) continue;
                    const r = data[i]!;
                    const g = data[i + 1]!;
                    const b = data[i + 2]!;
                    if (!this.isNeutral(r, g, b, 12)) continue;
                    const br = (r * 0.299 + g * 0.587 + b * 0.114) / 255;
                    data[i] = Math.round(bgR! + (fgR! - bgR!) * (1 - br));
                    data[i + 1] = Math.round(bgG! + (fgG! - bgG!) * (1 - br));
                    data[i + 2] = Math.round(bgB! + (fgB! - bgB!) * (1 - br));
                }
                offCtx.putImageData(imageData, 0, 0);
                drew = true;
                drawBack();
            } else if (type === "replace") {
                for (let i = 0; i < data.length; i += 4) {
                    const r = data[i]!;
                    const g = data[i + 1]!;
                    const b = data[i + 2]!;
                    const avg = (r + g + b) / 3;
                    const neutral = this.isNeutral(r, g, b, 1);
                    if (neutral && avg > 200) {
                        data[i] = bgR!;
                        data[i + 1] = bgG!;
                        data[i + 2] = bgB!;
                    } else if (neutral && avg < 50) {
                        data[i] = fgR!;
                        data[i + 1] = fgG!;
                        data[i + 2] = fgB!;
                    }
                }
                offCtx.putImageData(imageData, 0, 0);
                drew = true;
                drawBack();
            } else if (type === "invert") {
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
                offCtx.putImageData(imageData, 0, 0);
                drew = true;
                drawBack();
            } else {
                // save/restore 隔离 globalAlpha=0.8 防止泄漏；保留非 source-over 的混合模式（multiply/screen 等）
                this.ctx.save();
                try {
                    const op = this.ctx.globalCompositeOperation;
                    if (!op || op === "source-over") {
                        this.ctx.globalCompositeOperation = "source-over";
                        this.ctx.globalAlpha = entirePage ? 1 : 0.8;
                    }
                    drew = true;
                    this.origDrawImage(...args);
                } finally {
                    this.ctx.restore();
                }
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

    private isNeutral(r: number, g: number, b: number, dev: number): boolean {
        return (
            Math.abs(r - g) < dev &&
            Math.abs(r - b) < dev &&
            Math.abs(g - b) < dev
        );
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
            return Blender.gamutMapLab(targetL, hue, targetChroma);
        }
        const targetL =
            bg.lightness < 50
                ? 50 + (100 - bg.lightness) * 0.3
                : 25 + bg.lightness * 0.3;
        const targetChroma = Math.max(origChroma * 1.2, 20);
        return Blender.gamutMapLab(targetL, hue, targetChroma);
    }
}

export type { LabTheme as PdfPageTheme };
