// @vitest-environment jsdom
// Track A: PDF 纯文本 arXiv 零侵入覆盖层 + DOM/HTML 自动链接化单元测试。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
    linkifyArxivText,
    unlinkSelfArxiv,
} from "../reader/logic/arxivLinkify";
import { createPdfArxivOverlay } from "../reader/pdf/pdfArxivOverlay";

type Listener = (evt: { pageNumber?: number }) => void;

function makeBus() {
    const map = new Map<string, Set<Listener>>();
    return {
        on(name: string, fn: Listener) {
            let set = map.get(name);
            if (!set) {
                set = new Set();
                map.set(name, set);
            }
            set.add(fn);
        },
        off(name: string, fn: Listener) {
            map.get(name)?.delete(fn);
        },
        emit(name: string, evt: { pageNumber?: number } = {}) {
            for (const fn of map.get(name) ?? []) fn(evt);
        },
        listenerCount(name: string) {
            return map.get(name)?.size ?? 0;
        },
    };
}

function rect(x: number, y: number, w: number, h: number): DOMRect {
    return {
        x,
        y,
        left: x,
        top: y,
        right: x + w,
        bottom: y + h,
        width: w,
        height: h,
        toJSON: () => ({}),
    } as DOMRect;
}

function makePage(opts: {
    spans: string[];
    nativeLinks?: Array<{ href: string; r: DOMRect }>;
    annotBeforeText?: boolean;
    endOfContent?: string;
    rotation?: string;
}) {
    const pageDiv = document.createElement("div");
    pageDiv.className = "page";
    pageDiv.dataset.pageNumber = "1";
    if (opts.rotation != null) {
        pageDiv.setAttribute("data-main-rotation", opts.rotation);
    }
    vi.spyOn(pageDiv, "getBoundingClientRect").mockReturnValue(
        rect(100, 200, 400, 500),
    );

    const canvas = document.createElement("canvas");
    pageDiv.appendChild(canvas);

    const textLayer = document.createElement("div");
    textLayer.className = "textLayer";
    for (const s of opts.spans) {
        const sp = document.createElement("span");
        sp.textContent = s;
        textLayer.appendChild(sp);
    }
    if (opts.endOfContent) {
        const eoc = document.createElement("div");
        eoc.className = "endOfContent";
        eoc.textContent = opts.endOfContent;
        textLayer.appendChild(eoc);
    }
    pageDiv.appendChild(textLayer);

    const addAnnotLayer = () => {
        const annotLayer = document.createElement("div");
        annotLayer.className = "annotationLayer";
        for (const nl of opts.nativeLinks ?? []) {
            const sec = document.createElement("section");
            sec.className = "linkAnnotation";
            const a = document.createElement("a");
            a.setAttribute("href", nl.href);
            vi.spyOn(a, "getBoundingClientRect").mockReturnValue(nl.r);
            sec.appendChild(a);
            annotLayer.appendChild(sec);
        }
        pageDiv.appendChild(annotLayer);
        return annotLayer;
    };

    if (opts.annotBeforeText) addAnnotLayer();
    return { pageDiv, textLayer, addAnnotLayer };
}

describe("createPdfArxivOverlay", () => {
    let origGetClientRects: (() => DOMRectList) | undefined;
    let rectByText: (selected: string) => DOMRect[];

    beforeEach(() => {
        rectByText = () => [rect(140, 250, 80, 12)];
        origGetClientRects = Range.prototype.getClientRects;
        Range.prototype.getClientRects = function () {
            const list = rectByText(this.toString());
            return Object.assign(list, {
                item: (i: number) => list[i] ?? null,
            }) as unknown as DOMRectList;
        };
    });

    afterEach(() => {
        if (origGetClientRects) {
            Range.prototype.getClientRects = origGetClientRects;
        }
        document.body.innerHTML = "";
        vi.restoreAllMocks();
    });

    it("跨 span 拼接命中、绝不改 .textLayer DOM，并插在 .textLayer 后 / .annotationLayer 前", () => {
        const { pageDiv, textLayer, addAnnotLayer } = makePage({
            spans: ["arXiv", ":2301", ".12345", " and hep-", "th/9901001"],
            endOfContent: "arXiv:2401.99999",
        });
        addAnnotLayer();
        document.body.appendChild(pageDiv);
        const beforeHtml = textLayer.innerHTML;

        const bus = makeBus();
        const ov = createPdfArxivOverlay(
            {
                eventBus: bus,
                viewer: { pagesRotation: 0 },
                pageDiv: (p) => (p === 1 ? pageDiv : undefined),
            },
            () => null,
        );

        const seen: string[] = [];
        rectByText = (s) => {
            seen.push(s);
            return s.includes("2301")
                ? [rect(140, 250, 80, 10)]
                : [rect(240, 250, 60, 10), rect(140, 250, 1, 10)]; // 过滤 <2px 退化矩形
        };

        bus.emit("textlayerrendered", { pageNumber: 1 });

        expect(textLayer.innerHTML).toBe(beforeHtml);
        const layer = pageDiv.querySelector<HTMLElement>(
            ":scope > .arxiv-overlay",
        )!;
        expect(layer).not.toBeNull();
        expect(layer.previousElementSibling).toBe(textLayer);
        expect(layer.nextElementSibling?.className).toBe("annotationLayer");

        const hits = [
            ...layer.querySelectorAll<HTMLAnchorElement>("a.arxiv-hit"),
        ];
        expect(hits.map((h) => h.dataset.arxivId)).toEqual([
            "2301.12345",
            "hep-th/9901001",
        ]);
        expect(hits[0]!.href).toBe("https://arxiv.org/abs/2301.12345");
        expect(hits[0]!.target).toBe("_blank");
        expect(hits[0]!.rel).toBe("noopener noreferrer");
        expect(hits[0]!.getAttribute("aria-label")).toBe("arXiv:2301.12345");
        expect(hits[0]!.style.left).toBe("10%");
        expect(hits[0]!.style.top).toBe("10%");
        expect(hits[0]!.style.width).toBe("20%");
        expect(hits[0]!.style.height).toBe("2%");
        expect(seen).toEqual(["arXiv:2301.12345", "hep-th/9901001"]);

        ov.dispose();
        expect(pageDiv.querySelector(".arxiv-overlay")).toBeNull();
        expect(bus.listenerCount("textlayerrendered")).toBe(0);
    });

    it("跨 span 拼接区分句尾边界与真续接（al.+arXiv:、preprint:+arXiv:、hep-th+/9901001、v2）", () => {
        const { pageDiv } = makePage({
            spans: [
                "We follow Smith et al.",
                "arXiv:2301",
                ".12345",
                "v2",
                " preprint:",
                "arXiv:2302.12345",
                " hep-th",
                "/9901001",
                " baz",
                "/0309136",
            ],
        });
        document.body.appendChild(pageDiv);
        const bus = makeBus();
        const ov = createPdfArxivOverlay(
            {
                eventBus: bus,
                viewer: { pagesRotation: 0 },
                pageDiv: (p) => (p === 1 ? pageDiv : undefined),
            },
            () => null,
        );
        bus.emit("textlayerrendered", { pageNumber: 1 });
        const ids = [
            ...pageDiv.querySelectorAll<HTMLAnchorElement>("a.arxiv-hit"),
        ].map((a) => a.dataset.arxivId);
        expect(ids).toEqual(["2301.12345v2", "2302.12345", "hep-th/9901001"]);
        ov.dispose();
    });

    it("reset() 剥离后在 scalechanging / pagerender 重挂并插在 .annotationLayer 前", () => {
        const { pageDiv, addAnnotLayer } = makePage({
            spans: ["arXiv:2301.12345"],
        });
        addAnnotLayer();
        document.body.appendChild(pageDiv);
        const bus = makeBus();
        const ov = createPdfArxivOverlay(
            {
                eventBus: bus,
                viewer: { pagesRotation: 0 },
                pageDiv: (p) => (p === 1 ? pageDiv : undefined),
            },
            () => null,
        );
        bus.emit("textlayerrendered", { pageNumber: 1 });
        const layer = pageDiv.querySelector<HTMLElement>(".arxiv-overlay")!;
        expect(layer).not.toBeNull();

        // 模拟 PDFPageView.reset() 移除 .arxiv-overlay
        layer.remove();
        expect(pageDiv.querySelector(".arxiv-overlay")).toBeNull();
        bus.emit("scalechanging");
        const reattached =
            pageDiv.querySelector<HTMLElement>(".arxiv-overlay")!;
        expect(reattached).toBe(layer);
        expect(reattached.nextElementSibling?.className).toBe(
            "annotationLayer",
        );

        // 再次被剥离，由 pagerender 恢复
        layer.remove();
        bus.emit("pagerender", { pageNumber: 1 });
        expect(pageDiv.querySelector(".arxiv-overlay")).toBe(layer);
        ov.dispose();
    });

    it("linkannotationsadded 去重并精确打标 data-arxiv-native（排除自引用与非 arXiv URL）", () => {
        const { pageDiv, addAnnotLayer } = makePage({
            spans: ["arXiv:2301.12345"],
        });
        document.body.appendChild(pageDiv);
        rectByText = () => [rect(140, 250, 80, 12)];

        const bus = makeBus();
        const ov = createPdfArxivOverlay(
            {
                eventBus: bus,
                viewer: { pagesRotation: 0 },
                pageDiv: (p) => (p === 1 ? pageDiv : undefined),
            },
            () => "2409.00001",
        );
        bus.emit("textlayerrendered", { pageNumber: 1 });
        expect(pageDiv.querySelectorAll("a.arxiv-hit")).toHaveLength(1);

        const annotLayer = addAnnotLayer();
        const makeNative = (href: string, r: DOMRect) => {
            const sec = document.createElement("section");
            sec.className = "linkAnnotation";
            const a = document.createElement("a");
            a.setAttribute("href", href);
            vi.spyOn(a, "getBoundingClientRect").mockReturnValue(r);
            sec.appendChild(a);
            annotLayer.appendChild(sec);
            return a;
        };
        const ext = makeNative(
            "https://arxiv.org/abs/2301.12345",
            rect(140, 250, 80, 12),
        );
        const self = makeNative(
            "https://arxiv.org/abs/2409.00001v2",
            rect(260, 250, 80, 12),
        );
        const other = makeNative(
            "https://example.com/arxiv.org/abs/2301.12345",
            rect(360, 250, 80, 12),
        );

        bus.emit("linkannotationsadded", { pageNumber: 1 });
        expect(pageDiv.querySelector(".arxiv-overlay")).toBeNull();
        expect(ext.dataset.arxivNative).toBe("1");
        expect(self.dataset.arxivNative).toBeUndefined();
        expect(other.dataset.arxivNative).toBeUndefined();
        ov.dispose();
    });

    it("过滤自引用与旋转页", () => {
        const { pageDiv } = makePage({
            spans: ["arXiv:2301.12345v2 and arXiv:2401.00001"],
        });
        document.body.appendChild(pageDiv);
        const viewer = { pagesRotation: 0 };
        const bus = makeBus();
        const ov = createPdfArxivOverlay(
            {
                eventBus: bus,
                viewer,
                pageDiv: (p) => (p === 1 ? pageDiv : undefined),
            },
            () => "https://arxiv.org/abs/2301.12345",
        );

        bus.emit("textlayerrendered", { pageNumber: 1 });
        const ids = [
            ...pageDiv.querySelectorAll<HTMLAnchorElement>("a.arxiv-hit"),
        ].map((a) => a.dataset.arxivId);
        expect(ids).toEqual(["2401.00001"]);

        viewer.pagesRotation = 90;
        bus.emit("textlayerrendered", { pageNumber: 1 });
        expect(pageDiv.querySelector(".arxiv-overlay")).toBeNull();

        viewer.pagesRotation = 0;
        pageDiv.setAttribute("data-main-rotation", "180");
        bus.emit("textlayerrendered", { pageNumber: 1 });
        expect(pageDiv.querySelector(".arxiv-overlay")).toBeNull();
        ov.dispose();
    });

    it("annotationlayerrendered 早到时在渲染期跳过同 ID 原生链接重叠", () => {
        const { pageDiv } = makePage({
            spans: ["arXiv:2301.12345 and arXiv:2401.00001"],
            nativeLinks: [
                {
                    href: "https://arxiv.org/abs/2301.12345v3",
                    r: rect(140, 250, 80, 12),
                },
                // 不同 ID 即使重叠也不误删
                {
                    href: "https://arxiv.org/abs/1706.03762",
                    r: rect(240, 250, 80, 12),
                },
            ],
            annotBeforeText: true,
        });
        document.body.appendChild(pageDiv);
        rectByText = (s) =>
            s.includes("2301")
                ? [rect(140, 250, 80, 12)]
                : [rect(240, 250, 80, 12)];

        const bus = makeBus();
        const ov = createPdfArxivOverlay(
            {
                eventBus: bus,
                viewer: { pagesRotation: 0 },
                pageDiv: (p) => (p === 1 ? pageDiv : undefined),
            },
            () => null,
        );
        bus.emit("textlayerrendered", { pageNumber: 1 });

        const ids = [
            ...pageDiv.querySelectorAll<HTMLAnchorElement>("a.arxiv-hit"),
        ].map((a) => a.dataset.arxivId);
        expect(ids).toEqual(["2401.00001"]);
        ov.dispose();
    });

    it("annotationlayerrendered 晚到时执行 pruneOverlaps 并清理空覆盖层", () => {
        const { pageDiv, addAnnotLayer } = makePage({
            spans: ["arXiv:2301.12345"],
        });
        document.body.appendChild(pageDiv);
        rectByText = () => [rect(140, 250, 80, 12)];

        const bus = makeBus();
        const ov = createPdfArxivOverlay(
            {
                eventBus: bus,
                viewer: { pagesRotation: 0 },
                pageDiv: (p) => (p === 1 ? pageDiv : undefined),
            },
            () => null,
        );
        bus.emit("textlayerrendered", { pageNumber: 1 });
        expect(pageDiv.querySelectorAll("a.arxiv-hit")).toHaveLength(1);

        // 模拟晚到的原生链接层（重叠比例 > 0.35 但中心未落入）
        const annotLayer = addAnnotLayer();
        const sec = document.createElement("section");
        sec.className = "linkAnnotation";
        const a = document.createElement("a");
        a.setAttribute("href", "https://doi.org/10.48550/arXiv.2301.12345");
        vi.spyOn(a, "getBoundingClientRect").mockReturnValue(
            rect(140, 250, 32, 12), // 40% 重叠 > 35%
        );
        sec.appendChild(a);
        annotLayer.appendChild(sec);

        bus.emit("annotationlayerrendered", { pageNumber: 1 });
        expect(pageDiv.querySelector(".arxiv-overlay")).toBeNull();
        ov.dispose();
    });
});

describe("linkifyArxivText", () => {
    it("保持 textContent 逐字节不变、跳过禁用容器并过滤自引用", () => {
        const root = document.createElement("div");
        root.innerHTML = [
            "<p>See arXiv:2303.08774[cs.CL] and hep-th/9901001, self arXiv:2401.00001v2.</p>",
            '<p><a href="https://example.com">arXiv:1706.03762</a></p>',
            "<p><code>arXiv:1706.03762</code><pre>arXiv:1706.03762</pre></p>",
            '<p><span class="katex">arXiv:1706.03762</span><span class="ltx_Math">arXiv:1706.03762</span><span class="math">arXiv:1706.03762</span></p>',
            '<p><span data-ph="x">arXiv:1706.03762</span><span class="cite-ref">arXiv:1706.03762</span><span class="bib-anchor">arXiv:1706.03762</span></p>',
            '<p><span class="chunk-badge">arXiv:1706.03762</span><button class="chunk-retx">arXiv:1706.03762</button></p>',
            '<p><span class="ph-tok">arXiv:1706.03762</span><mjx-container>arXiv:1706.03762</mjx-container><math>arXiv:1706.03762</math><svg><text>arXiv:1706.03762</text></svg><textarea>arXiv:1706.03762</textarea><noscript>arXiv:1706.03762</noscript></p>',
            "<script>var x = 'arXiv:1706.03762';</script><style>.x::after{content:'arXiv:1706.03762'}</style>",
        ].join("");
        const beforeText = root.textContent;

        linkifyArxivText(root, "2401.00001");
        expect(root.textContent).toBe(beforeText);

        const hits = [
            ...root.querySelectorAll<HTMLAnchorElement>("a.arxiv-hit"),
        ];
        expect(
            hits.map((h) => [h.textContent, h.dataset.arxivId, h.href]),
        ).toEqual([
            [
                "arXiv:2303.08774",
                "2303.08774",
                "https://arxiv.org/abs/2303.08774",
            ],
            [
                "hep-th/9901001",
                "hep-th/9901001",
                "https://arxiv.org/abs/hep-th/9901001",
            ],
        ]);
        for (const h of hits) {
            expect(h.target).toBe("_blank");
            expect(h.rel).toBe("noopener noreferrer");
        }

        // 幂等再跑一次
        linkifyArxivText(root, "2401.00001");
        expect(root.querySelectorAll("a.arxiv-hit")).toHaveLength(2);
        expect(root.textContent).toBe(beforeText);
    });

    it("unlinkSelfArxiv 在 currentArxivId 晚到时原地解包自引用链接", () => {
        const root = document.createElement("div");
        root.innerHTML =
            "<p>Self arXiv:2401.00001v2 and other arXiv:2301.12345.</p>";
        const beforeText = root.textContent;
        linkifyArxivText(root, null);
        expect(root.querySelectorAll("a.arxiv-hit")).toHaveLength(2);

        unlinkSelfArxiv(root, "https://arxiv.org/abs/2401.00001");
        const hits = [
            ...root.querySelectorAll<HTMLAnchorElement>("a.arxiv-hit"),
        ];
        expect(hits.map((h) => h.dataset.arxivId)).toEqual(["2301.12345"]);
        expect(root.textContent).toBe(beforeText);
    });
});
