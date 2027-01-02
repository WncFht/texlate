// @vitest-environment jsdom
// UsagesCard 重构单测：
//   - pdfDestIndex: convertToViewportPoint（含 /Rotate 旋转页）+ extractSiteContexts 流序抽句/缓存/abort
//   - pdfAnchors: bandElsAt 单双栏判定 + inspectAt 非 <a> 传 anchor=null
//   - pdfCards: 阅读序 (page, col, frac, fx) 排序 + 同句锁步去重 + ucardSeq 防竞态 + 标题规范化
//   - UsagesCard: 极简双段布局（无底栏/无序号前缀/无 p.x· 前缀）+ 内联 <mark class="usage-hit"> + 右对齐页码

import { afterEach, describe, expect, it, vi } from "vitest";
import { createRoot } from "solid-js";
import { render } from "solid-js/web";

import UsagesCard from "../reader/cards/UsagesCard";
import type { PdfDocLike } from "../reader/pdf/pdfDestIndex";
import {
    bandElsAt,
    bandElsNear,
    createPdfInspect,
} from "../reader/pdf/pdfAnchors";
import { usePdfCards } from "../reader/pdf/pdfCards";
import { createOverlayHost } from "../reader/state/overlayHost";
import {
    createPdfDestIndex,
    type PdfDestIndex,
    type SiteContext,
} from "../reader/pdf/pdfDestIndex";
import {
    buildTextAtoms,
    extractContextFromAtoms,
} from "../reader/pdf/pdfTextContext";
import type { PdfSession } from "../reader/pdf/pdfSession";
import { t } from "../i18n";

afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
});

const flushMicrotasks = async (n = 4) => {
    for (let i = 0; i < n; i++) await Promise.resolve();
};

describe("pdfDestIndex: 视口坐标与 extractSiteContexts 流序抽句", () => {
    it("commitAnnots 与 resolveDest 走 convertToViewportPoint 兼容 /Rotate 90° 旋转页", async () => {
        const vp = {
            width: 800,
            height: 600,
            // 90° CW: PDF (x, y) ∈ [0..600]×[0..800] -> viewport (y, x)
            convertToViewportPoint: (
                x: number,
                y: number,
            ): [number, number] => [y, x],
        };
        const doc = {
            getPage: async () => ({
                view: [0, 0, 600, 800],
                getViewport: () => vp,
                getAnnotations: async () => [
                    {
                        subtype: "Link",
                        annotationFlags: 0,
                        dest: "equation.2",
                        rect: [120, 200, 150, 240],
                    },
                ],
                getTextContent: async () => ({ items: [] }),
            }),
            getDestination: async () => [{ num: 0 }, { name: "XYZ" }, 180, 400],
            getPageIndex: async () => 0,
        } as unknown as PdfDocLike;

        const idx = createPdfDestIndex({
            pdfDoc: () => doc,
            numPages: () => 1,
            currentPage: () => 1,
        });

        await idx.scanPage(1);
        const site = idx.destSites.get("equation.2")![0]!;
        expect(site.rect).toEqual([200 / 800, 120 / 600, 240 / 800, 150 / 600]);
        expect(site.fx).toBeCloseTo(220 / 800, 5);
        expect(site.frac).toBeCloseTo(135 / 600, 5);

        const pt = await idx.resolveDest("equation.2");
        expect(pt?.fx).toBeCloseTo(400 / 800, 5);
        expect(pt?.frac).toBeCloseTo(180 / 600, 5);
    });

    it("extractSiteContexts 对未渲染页按流序抽取完整句、命中区间、连字符合并并缓存", async () => {
        const textCalls = new Map<number, number>();
        const mkPage = (items: unknown[]) => ({
            view: [0, 0, 600, 800],
            getViewport: () => ({
                width: 600,
                height: 800,
                convertToViewportPoint: (
                    x: number,
                    y: number,
                ): [number, number] => [x, 800 - y],
            }),
            getAnnotations: async () => [],
            getTextContent: async () => {
                return { items };
            },
        });
        const p5Items = [
            // 上一段落：|dy| > 2.2 * lineH，不应并入
            {
                str: "Previous paragraph ends.",
                transform: [10, 0, 0, 10, 60, 740],
                width: 120,
                height: 10,
            },
            // 当前句：跨行连字符 + 独立链接词 (2)
            {
                str: "The atten-",
                transform: [10, 0, 0, 10, 60, 700],
                width: 50,
                height: 10,
                hasEOL: true,
            },
            {
                str: "tion follows Eq.",
                transform: [10, 0, 0, 10, 60, 688],
                width: 70,
                height: 10,
            },
            {
                str: "(2)",
                transform: [10, 0, 0, 10, 134, 688],
                width: 16,
                height: 10,
            },
            {
                str: "directly. Next sentence.",
                transform: [10, 0, 0, 10, 154, 688],
                width: 110,
                height: 10,
            },
        ];
        const p17Items = [
            // 单 item 内含多余文本，靠比例切出 (2)
            {
                str: "See (2) later.",
                transform: [10, 0, 0, 10, 60, 500],
                width: 70,
                height: 10,
            },
        ];

        const doc = {
            getPage: async (n: number) => {
                textCalls.set(n, (textCalls.get(n) ?? 0) + 1);
                return mkPage(n === 5 ? p5Items : n === 17 ? p17Items : []);
            },
            getDestination: async () => null,
            getPageIndex: async () => 0,
        } as unknown as PdfDocLike;

        const idx = createPdfDestIndex({
            pdfDoc: () => doc,
            numPages: () => 20,
            currentPage: () => 1,
        });

        const sites = [
            {
                page: 5,
                y: 688,
                rect: [
                    134 / 600,
                    (800 - 698) / 800,
                    150 / 600,
                    (800 - 688) / 800,
                ] as [number, number, number, number],
            },
            {
                page: 17,
                y: 500,
                rect: [
                    80 / 600,
                    (800 - 510) / 800,
                    95 / 600,
                    (800 - 500) / 800,
                ] as [number, number, number, number],
            },
        ];

        const ctxs = await idx.extractSiteContexts(sites);
        expect(ctxs[0]?.text).toBe("The attention follows Eq. (2) directly.");
        expect(ctxs[0]?.anchorText).toBe("(2)");
        expect(
            ctxs[0]?.hits.map(([s, e]) => ctxs[0]!.text.slice(s, e)),
        ).toEqual(["(2)"]);
        expect(ctxs[1]?.text).toBe("See (2) later.");
        expect(
            ctxs[1]?.hits.map(([s, e]) => ctxs[1]!.text.slice(s, e)),
        ).toEqual(["(2)"]);

        // 二次调用复用单页缓存
        await idx.extractSiteContexts([sites[0]!]);
        expect(textCalls.get(5)).toBe(1);
        expect(textCalls.get(17)).toBe(1);

        // abort 后不再返回新结果
        idx.abort();
        const afterAbort = await idx.extractSiteContexts([sites[0]!]);
        expect(afterAbort).toEqual([null]);
    });

    it("/Rotate 90° 真实旋转文本流经 buildTextAtoms + extractContextFromAtoms 正确抽句", () => {
        // 600×800 PDF 页面顺时针旋转 90° 后为 800×600 视口；内容流中横向文字用 [0,10,-10,0,x,y] 书写
        const vp = {
            width: 800,
            height: 600,
            convertToViewportPoint: (
                x: number,
                y: number,
            ): [number, number] => [y, x],
        };
        const items = [
            {
                str: "See Eq.",
                transform: [0, 10, -10, 0, 100, 120],
                width: 40,
                height: 10,
            },
            {
                str: "(2)",
                transform: [0, 10, -10, 0, 100, 165],
                width: 16,
                height: 10,
            },
            {
                str: "for proof.",
                transform: [0, 10, -10, 0, 100, 186],
                width: 50,
                height: 10,
            },
        ];
        const atoms = buildTextAtoms(items, vp, [0, 0, 600, 800]);
        // "(2)" 变换后视口框：x ∈ [165/800, 181/800], y ∈ [90/600, 100/600]
        const ctx = extractContextFromAtoms(atoms, [
            165 / 800,
            90 / 600,
            181 / 800,
            100 / 600,
        ]);
        expect(ctx?.text).toBe("See Eq. (2) for proof.");
        expect(ctx?.anchorText).toBe("(2)");
        expect(ctx?.hits.map(([s, e]) => ctx!.text.slice(s, e))).toEqual([
            "(2)",
        ]);
    });

    it("sliceIntra 括号吸附、中文跨行不插空格、命中末尾连字符保护、上标中位 refH", () => {
        const vp = {
            width: 600,
            height: 800,
            convertToViewportPoint: (
                x: number,
                y: number,
            ): [number, number] => [x, 800 - y],
        };
        // 比例字体下 rect 略偏只盖住 "2)" / 内部 "2" → 吸附成完整 "(2)"
        const cjkAtoms = buildTextAtoms(
            [
                {
                    str: "见式",
                    transform: [10, 0, 0, 10, 60, 700],
                    width: 20,
                    height: 10,
                    hasEOL: true,
                },
                {
                    str: "(2)",
                    transform: [10, 0, 0, 10, 60, 688],
                    width: 15,
                    height: 10,
                    hasEOL: true,
                },
                {
                    str: "所示。",
                    transform: [10, 0, 0, 10, 60, 676],
                    width: 30,
                    height: 10,
                },
            ],
            vp,
            [0, 0, 600, 800],
        );
        const cjkCtx = extractContextFromAtoms(cjkAtoms, [
            60 / 600,
            (800 - 698) / 800,
            75 / 600,
            (800 - 688) / 800,
        ]);
        expect(cjkCtx?.text).toBe("见式(2)所示。");

        const snapAtoms = buildTextAtoms(
            [
                {
                    str: "see式(2)now",
                    transform: [10, 0, 0, 10, 60, 700],
                    width: 100,
                    height: 10,
                },
            ],
            vp,
            [0, 0, 600, 800],
        );
        const snapCtx = extractContextFromAtoms(snapAtoms, [
            110 / 600,
            (800 - 710) / 800,
            122 / 600,
            (800 - 700) / 800,
        ]);
        expect(snapCtx?.anchorText).toBe("(2)");

        // 命中词本身以连字符结尾（k1 处于行尾）时不得误删并钳位越界 hitEnd
        const hyAtoms = buildTextAtoms(
            [
                {
                    str: "sub-",
                    transform: [10, 0, 0, 10, 60, 700],
                    width: 24,
                    height: 10,
                    hasEOL: true,
                },
                {
                    str: "module here.",
                    transform: [10, 0, 0, 10, 60, 688],
                    width: 60,
                    height: 10,
                },
            ],
            vp,
            [0, 0, 600, 800],
        );
        const hyCtx = extractContextFromAtoms(hyAtoms, [
            60 / 600,
            (800 - 710) / 800,
            84 / 600,
            (800 - 700) / 800,
        ]);
        expect(hyCtx?.anchorText).toBe("sub-");
        expect(hyCtx?.hits.map(([s, e]) => hyCtx!.text.slice(s, e))).toEqual([
            "sub-",
        ]);

        // 命中 6pt 上标时 refH 取附近 10pt 正文中位高度，不截断正常行距上下文
        const supAtoms = buildTextAtoms(
            [
                {
                    str: "Prior line with context",
                    transform: [10, 0, 0, 10, 60, 700],
                    width: 120,
                    height: 10,
                },
                {
                    str: "2",
                    transform: [6, 0, 0, 6, 182, 704],
                    width: 6,
                    height: 6,
                    hasEOL: true,
                },
                {
                    str: "follows smoothly.",
                    transform: [10, 0, 0, 10, 60, 686],
                    width: 90,
                    height: 10,
                },
            ],
            vp,
            [0, 0, 600, 800],
        );
        const supCtx = extractContextFromAtoms(supAtoms, [
            182 / 600,
            (800 - 710) / 800,
            188 / 600,
            (800 - 704) / 800,
        ]);
        expect(supCtx?.text).toBe(
            "Prior line with context 2 follows smoothly.",
        );
    });

    it("瞬时失败不污染缓存且无 12 页硬截断（14 页全部可抽）", async () => {
        let failOnce = true;
        const doc = {
            getPage: async (n: number) => ({
                view: [0, 0, 600, 800],
                getViewport: () => ({
                    width: 600,
                    height: 800,
                    convertToViewportPoint: (
                        x: number,
                        y: number,
                    ): [number, number] => [x, 800 - y],
                }),
                getTextContent: async () => {
                    if (n === 1 && failOnce) {
                        failOnce = false;
                        throw new Error("transient");
                    }
                    return {
                        items: [
                            {
                                str: `Page ${n} ref.`,
                                transform: [10, 0, 0, 10, 60, 700],
                                width: 60,
                                height: 10,
                            },
                        ],
                    };
                },
            }),
            getDestination: async () => null,
            getPageIndex: async () => 0,
        } as unknown as PdfDocLike;

        const idx = createPdfDestIndex({
            pdfDoc: () => doc,
            numPages: () => 20,
            currentPage: () => 1,
        });
        const sites = Array.from({ length: 14 }, (_, i) => ({
            page: i + 1,
            y: 700,
            rect: [60 / 600, 90 / 800, 120 / 600, 100 / 800] as [
                number,
                number,
                number,
                number,
            ],
        }));

        const first = await idx.extractSiteContexts(sites);
        expect(first[0]).toBeNull();
        expect(first[13]?.text).toBe("Page 14 ref.");

        // 瞬时失败的 page 1 重试成功
        const retry = await idx.extractSiteContexts([sites[0]!]);
        expect(retry[0]?.text).toBe("Page 1 ref.");
    });
});

describe("pdfAnchors: bandElsAt 单双栏判定与 inspectAt 传参", () => {
    const mkSpan = (
        left: number,
        width: number,
        top: number,
        height: number,
        text: string,
    ) => {
        const sp = document.createElement("span");
        sp.textContent = text;
        Object.defineProperties(sp, {
            offsetLeft: { value: left },
            offsetWidth: { value: width },
            offsetTop: { value: top },
            offsetHeight: { value: height },
        });
        return sp;
    };

    it("单栏页跳过 COL_X_SPLIT 切分以保留右对齐公式号 (2)", () => {
        const div = document.createElement("div");
        Object.defineProperties(div, {
            offsetWidth: { value: 1000 },
            offsetHeight: { value: 1000 },
        });
        const tl = document.createElement("div");
        tl.className = "textLayer";
        // 多条跨中线正文行 -> 单栏
        tl.append(
            mkSpan(120, 720, 100, 20, "Body line one across the page"),
            mkSpan(120, 720, 140, 20, "Body line two across the page"),
            mkSpan(360, 280, 220, 20, "x + y = z"),
            mkSpan(860, 30, 220, 20, "(2)"),
        );
        div.appendChild(tl);
        const els = bandElsAt(() => div, { page: 1, fraction: 0.225, x: 0.36 });
        expect(els.map((e) => e.textContent)).toEqual(["x + y = z", "(2)"]);
    });

    it("双栏页仍按 COL_X_SPLIT 切分左右栏", () => {
        const div = document.createElement("div");
        Object.defineProperties(div, {
            offsetWidth: { value: 1000 },
            offsetHeight: { value: 1000 },
        });
        const tl = document.createElement("div");
        tl.className = "textLayer";
        tl.append(
            mkSpan(80, 340, 200, 20, "Left column"),
            mkSpan(540, 340, 200, 20, "Right column"),
            mkSpan(80, 340, 240, 20, "Left line 2"),
            mkSpan(540, 340, 240, 20, "Right line 2"),
        );
        div.appendChild(tl);
        const left = bandElsAt(() => div, { page: 1, fraction: 0.205, x: 0.2 });
        expect(left.map((e) => e.textContent)).toEqual(["Left column"]);
    });

    it("双栏首页顶部 30% 全宽标题/摘要不误判为单栏；bandElsNear 仅查询 1 次 allSpans", () => {
        const div = document.createElement("div");
        Object.defineProperties(div, {
            offsetWidth: { value: 1000 },
            offsetHeight: { value: 1000 },
        });
        const tl = document.createElement("div");
        tl.className = "textLayer";
        tl.append(
            // 顶部 30% 全宽标题与摘要
            mkSpan(100, 800, 60, 24, "Full-width paper title"),
            mkSpan(120, 760, 140, 20, "Full-width abstract line one"),
            mkSpan(120, 760, 170, 20, "Full-width abstract line two"),
            // 下 70% 双栏正文
            mkSpan(80, 340, 400, 20, "Left body A"),
            mkSpan(540, 340, 400, 20, "Right body A"),
            mkSpan(80, 340, 440, 20, "Left body B"),
            mkSpan(540, 340, 440, 20, "Right body B"),
        );
        div.appendChild(tl);
        const spy = vi.spyOn(div, "querySelectorAll");
        const els = bandElsNear(() => div, 1, 0.405, 0.2);
        expect(els.map((e) => e.textContent)).toEqual(["Left body A"]);
        expect(spy).toHaveBeenCalledTimes(1);
    });

    it("inspectAt 对非 <a> 命中向 openUsagesFor 传 anchor = null", () => {
        const container = document.createElement("div");
        const page = document.createElement("div");
        page.setAttribute("data-page-number", "1");
        page.getBoundingClientRect = () =>
            ({
                left: 0,
                top: 0,
                width: 1000,
                height: 1000,
                right: 1000,
                bottom: 1000,
            }) as DOMRect;
        const tl = document.createElement("div");
        tl.className = "textLayer";
        const span = document.createElement("span");
        span.textContent = "random span";
        tl.appendChild(span);
        page.appendChild(tl);
        container.appendChild(page);
        document.body.appendChild(container);

        const orig = document.elementFromPoint;
        document.elementFromPoint = () => span;
        const openUsagesFor = vi.fn().mockReturnValue(true);
        try {
            const inspect = createPdfInspect({
                container: () => container,
                destIndex: {
                    destNames: new Set(["equation.2"]),
                    destSites: new Map(),
                    destPos: new Map([
                        [1, [{ name: "equation.2", frac: 0.3, fx: 0.5 }]],
                    ]),
                    ensureAllDestPoints: async () => undefined,
                } as unknown as PdfDestIndex,
                pageDiv: () => page,
                openCard: vi.fn(),
                openUsagesFor,
            });
            expect(inspect.inspectAt(500, 300)).toBe(true);
            expect(openUsagesFor).toHaveBeenCalledWith("equation.2", null, {
                left: 499,
                right: 501,
                top: 299,
                bottom: 301,
            });
        } finally {
            document.elementFromPoint = orig;
        }
    });
});

describe("pdfCards: 排序、锁步去重、ucardSeq 竞态与标签规范化", () => {
    it("按 (page, col, frac, fx) 排序，同句锁步去重并合并 hits，usageJumps 严格 1:1", async () => {
        const container = document.createElement("div");
        container.getBoundingClientRect = () =>
            ({
                left: 0,
                top: 0,
                width: 800,
                height: 800,
                right: 800,
                bottom: 800,
            }) as DOMRect;
        const goToDestination = vi.fn().mockResolvedValue(undefined);
        const fakeSession = {
            viewer: { container },
            loaded: () => false,
            eventBus: { on: vi.fn(), off: vi.fn() },
            linkService: { goToDestination },
        } as unknown as PdfSession;

        const destSites = new Map([
            [
                "equation.2",
                [
                    { page: 6, y: 200, frac: 0.7, fx: 0.2 },
                    { page: 2, y: 500, frac: 0.2, fx: 0.7 }, // 同页右栏 -> 应排在左栏后
                    { page: 2, y: 300, frac: 0.6, fx: 0.2 }, // 同页左栏，同句第 1 处
                    { page: 2, y: 300, frac: 0.65, fx: 0.25 }, // 同页左栏，同句第 2 处（去重合并）
                ],
            ],
        ]);
        const destIndex = {
            destNames: new Set(["equation.2"]),
            destSites,
            destPoint: new Map(),
            allAnnotScanned: () => true,
            version: () => 0,
            ensureAllPages: async () => undefined,
            extractSiteContexts: async (
                ordered: readonly {
                    page: number;
                    y: number;
                    frac?: number;
                    fx?: number;
                }[],
            ): Promise<(SiteContext | null)[]> =>
                ordered.map((s) => {
                    if (s.page === 6) {
                        return {
                            text: "Later on page six Eq. (2).",
                            hits: [[22, 25]],
                            anchorText: "(2)",
                        };
                    }
                    if (s.fx && s.fx >= 0.45) {
                        return {
                            text: "Right column Eq. (2).",
                            hits: [[17, 20]],
                            anchorText: "(2)",
                        };
                    }
                    const isFirst = s.frac === 0.6;
                    return {
                        text: "Both (2) and (2) appear here.",
                        hits: [isFirst ? [5, 8] : [13, 16]],
                        anchorText: "2",
                    };
                }),
        } as unknown as PdfDestIndex;

        await createRoot(async (dispose) => {
            const overlay = createOverlayHost();
            const cards = usePdfCards({
                side: "original",
                overlay,
                session: () => fakeSession,
                paneEl: () => container,
                destIndex,
                pageDiv: () => undefined,
                bibIndex: () => undefined,
            });
            expect(cards.openUsagesFor("equation.2", null)).toBe(true);
            await flushMicrotasks(6);

            const cur = overlay.activeCard();
            expect(cur?.kind).toBe("usages");
            if (cur?.kind !== "usages") throw new Error("expected usages card");
            expect(cur.entry.target.label).toMatch(/\(2\)$/);
            expect(cur.entry.sites).toHaveLength(3);
            expect(cur.entry.sites.map((s) => s.order)).toEqual([0, 1, 2]);
            expect(cur.entry.sites.map((s) => s.page)).toEqual([2, 2, 6]);
            // 同句两个命中区间均被合并
            expect(cur.entry.sites[0]!.hits).toEqual([
                [5, 8],
                [13, 16],
            ]);
            cur.onJump(cur.entry.sites[0]!);
            expect(goToDestination).toHaveBeenLastCalledWith([
                1,
                { name: "XYZ" },
                null,
                300,
                null,
            ]);
            cur.onJump(cur.entry.sites[1]!);
            expect(goToDestination).toHaveBeenLastCalledWith([
                1,
                { name: "XYZ" },
                null,
                500,
                null,
            ]);
            cur.onJump(cur.entry.sites[2]!);
            expect(goToDestination).toHaveBeenLastCalledWith([
                5,
                { name: "XYZ" },
                null,
                200,
                null,
            ]);
            dispose();
        });
    });

    it("ucardSeq 防异步竞态覆盖：旧目标晚返回不覆盖新目标", async () => {
        const container = document.createElement("div");
        container.getBoundingClientRect = () =>
            ({
                left: 0,
                top: 0,
                width: 800,
                height: 800,
                right: 800,
                bottom: 800,
            }) as DOMRect;
        const goToDestination = vi.fn().mockResolvedValue(undefined);
        const fakeSession = {
            viewer: { container },
            loaded: () => false,
            eventBus: { on: vi.fn(), off: vi.fn() },
            linkService: { goToDestination },
        } as unknown as PdfSession;

        const resolvers: Array<() => void> = [];
        const destIndex = {
            destNames: new Set(["figure.caption.5", "table.3"]),
            destSites: new Map([
                ["figure.caption.5", [{ page: 3, y: 400, frac: 0.4, fx: 0.2 }]],
                ["table.3", [{ page: 4, y: 500, frac: 0.5, fx: 0.2 }]],
            ]),
            destPoint: new Map(),
            allAnnotScanned: () => false,
            version: () => 0,
            ensureAllPages: () =>
                new Promise<void>((resolve) => {
                    resolvers.push(resolve);
                }),
            extractSiteContexts: async (ordered: readonly { page: number }[]) =>
                ordered.map((s) => ({
                    text: s.page === 3 ? "Old figure ref" : "New table 3 ref",
                    hits: s.page === 3 ? [[4, 10]] : [[4, 11]],
                    anchorText: s.page === 3 ? "" : "3",
                })),
        } as unknown as PdfDestIndex;

        await createRoot(async (dispose) => {
            const overlay = createOverlayHost();
            const cards = usePdfCards({
                side: "original",
                overlay,
                session: () => fakeSession,
                paneEl: () => container,
                destIndex,
                pageDiv: () => undefined,
                bibIndex: () => undefined,
            });
            cards.openUsagesFor("figure.caption.5", null);
            // *.caption.* 不得被误猜成 "图 5" / "Fig. 5"
            const initCard = overlay.activeCard();
            expect(initCard?.kind).toBe("usages");
            if (initCard?.kind === "usages") {
                expect(initCard.entry.target.label).not.toContain("5");
            }

            cards.openUsagesFor("table.3", null);
            // 先完成新请求，再完成旧请求
            resolvers[1]!();
            await flushMicrotasks(6);
            resolvers[0]!();
            await flushMicrotasks(6);

            const cur = overlay.activeCard();
            expect(cur?.kind).toBe("usages");
            if (cur?.kind !== "usages") throw new Error("expected usages card");
            expect(cur.entry.target.id).toBe("table.3");
            expect(cur.entry.target.label).toMatch(/3$/);
            expect(cur.entry.sites[0]!.text).toBe("New table 3 ref");

            cards.closeAll();
            expect(overlay.activeCard()).toBeNull();
            dispose();
        });
    });

    it("openUsagesFor 不被 ensureAllPages 串行阻塞，且 resolveLabel 跳过无编号 anchorText", async () => {
        const container = document.createElement("div");
        container.getBoundingClientRect = () =>
            ({
                left: 0,
                top: 0,
                width: 800,
                height: 800,
                right: 800,
                bottom: 800,
            }) as DOMRect;
        const goToDestination = vi.fn().mockResolvedValue(undefined);
        const fakeSession = {
            viewer: { container },
            loaded: () => false,
            eventBus: { on: vi.fn(), off: vi.fn() },
            linkService: { goToDestination },
        } as unknown as PdfSession;

        let releaseScan!: () => void;
        const destSites = new Map([
            [
                "equation.2",
                [
                    { page: 2, y: 500, frac: 0.3, fx: 0.2 },
                    { page: 2, y: 300, frac: 0.6, fx: 0.2 },
                ],
            ],
        ]);
        const destIndex = {
            destNames: new Set(["equation.2"]),
            destSites,
            destPoint: new Map(),
            allAnnotScanned: () => false,
            version: () => 0,
            ensureAllPages: () =>
                new Promise<void>((resolve) => {
                    releaseScan = resolve;
                }),
            extractSiteContexts: async (
                ordered: readonly { page: number; y: number }[],
            ) =>
                ordered.map((s) =>
                    s.y === 500
                        ? {
                              text: "See here for details.",
                              hits: [[4, 8]],
                              anchorText: "here",
                          }
                        : s.y === 300
                          ? {
                                text: "Then Eq. (2) holds.",
                                hits: [[9, 12]],
                                anchorText: "(2)",
                            }
                          : {
                                text: "Also Eq. (2) on p.9.",
                                hits: [[9, 12]],
                                anchorText: "(2)",
                            },
                ),
        } as unknown as PdfDestIndex;

        await createRoot(async (dispose) => {
            const overlay = createOverlayHost();
            const cards = usePdfCards({
                side: "original",
                overlay,
                session: () => fakeSession,
                paneEl: () => container,
                destIndex,
                pageDiv: () => undefined,
                bibIndex: () => undefined,
            });
            cards.openUsagesFor("equation.2", null);
            await flushMicrotasks(6);

            // ensureAllPages 尚未完成，首屏已知站点已完成抽句并跳过 "here" 命中 "(2)"
            const first = overlay.activeCard();
            expect(first?.kind).toBe("usages");
            if (first?.kind !== "usages")
                throw new Error("expected usages card");
            expect(first.entry.sites).toHaveLength(2);
            expect(first.entry.sites[0]!.text).toBe("See here for details.");
            expect(first.entry.target.label).toMatch(/\(2\)$/);

            // 补扫新增第 9 页站点后原子刷新
            destSites
                .get("equation.2")!
                .push({ page: 9, y: 400, frac: 0.5, fx: 0.2 });
            releaseScan();
            await flushMicrotasks(6);
            const updated = overlay.activeCard();
            expect(updated?.kind).toBe("usages");
            if (updated?.kind === "usages") {
                expect(updated.entry.sites).toHaveLength(3);
            }
            dispose();
        });
    });
});

describe("UsagesCard: 极简双段布局与内联命中高亮", () => {
    it("顶栏展示语义标题/计数/原位钮，无底栏与序号前缀，高亮 <mark class='usage-hit'> 并按需显示右对齐页码", () => {
        const host = document.createElement("div");
        document.body.appendChild(host);
        const onJump = vi.fn();
        const onJumpTarget = vi.fn();

        const dispose = render(
            () =>
                UsagesCard({
                    rect: { left: 10, right: 50, top: 10, bottom: 30 },
                    entry: {
                        target: {
                            kind: "equation",
                            el: null,
                            id: "equation.2",
                            label: "Eq. (2)",
                        },
                        sites: [
                            {
                                text: "Follows Eq. (2) directly.",
                                zhText: "直接遵循式 (2)。",
                                page: 4,
                                hits: [[12, 15]],
                                anchors: [],
                                block: null,
                                order: 0,
                                seq: null,
                            },
                            {
                                text: "DOM site without page.",
                                zhText: null,
                                hits: [[4, 8]],
                                anchors: [],
                                block: null,
                                order: 1,
                                seq: null,
                            },
                        ],
                    },
                    onJump,
                    onJumpTarget,
                }),
            host,
        );

        try {
            const card = document.body.querySelector(".usage-card")!;
            expect(card.querySelector(".usage-card-foot")).toBeNull();
            expect(card.querySelector(".usage-card-idx")).toBeNull();
            expect(
                card.querySelector(".usage-card-head .usage-card-jump")
                    ?.textContent,
            ).toBe(t.usages.jumpTo);
            expect(card.querySelector(".usage-card-label")?.textContent).toBe(
                "Eq. (2)",
            );
            expect(
                card.querySelector(".usage-card-label")?.getAttribute("title"),
            ).toBe("Eq. (2)");

            const marks = [...card.querySelectorAll("mark.usage-hit")].map(
                (m) => m.textContent,
            );
            expect(marks).toEqual(["(2)", "site"]);

            const items = card.querySelectorAll(".usage-card-item");
            expect(
                items[0]!.querySelector(".usage-card-page")?.textContent,
            ).toBe("p.4");
            expect(
                items[0]!.querySelector(".usage-card-sent-zh")?.textContent,
            ).toBe("直接遵循式 (2)。");
            expect(items[1]!.querySelector(".usage-card-page")).toBeNull();

            (items[0] as HTMLButtonElement).click();
            expect(onJump).toHaveBeenCalledTimes(1);
            (
                card.querySelector(".usage-card-jump") as HTMLButtonElement
            ).click();
            expect(onJumpTarget).toHaveBeenCalledTimes(1);
        } finally {
            dispose();
        }
    });
});
