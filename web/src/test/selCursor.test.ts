// @vitest-environment jsdom
// selCursor —— 句游标模态（cursor e2e 剧本的 jsdom 对拍）。
// 14 断言面：v 进入 / j·k 移动 / ]·[ 块跳 / Home·End 端点不环绕 /
// Enter 真 Selection / c 复制 = sentenceRange 文本 / t 对侧同 sid /
// Esc·Tab 退出 / 重入记忆 / 零新增 tab 停点 / 模态按键不透全局。

import {
    afterEach,
    beforeEach,
    describe,
    expect,
    it,
    vi,
    type Mock,
} from "vitest";
import {
    beadTextOf,
    createCursorHost,
    makeCursor,
    makePdfCursor,
    segmentDoc,
    sentenceText,
    type Cursor,
    type SentMark,
} from "../reader/cmd/cursor";
import {
    buildSentMapIndex,
    createPdfSentOverlay,
    type PdfOverlayEventBus,
    type SentMap,
    type SentMapIndex,
} from "../reader/pdf/pdfSentOverlay";
import type { DualChunk } from "../api/client";
import type { Pos } from "../reader/logic/alignment";
import { t } from "../i18n";

const EN_HTML =
    `<div data-chunk="S0">Alpha four. Beta five.</div>` +
    `<figure data-chunk="F0"><img src="x.png"></figure>` + // 空句块——块跳坑位
    `<div data-chunk="S2">Gamma first. Delta other. Epsilon final.</div>` +
    `<div data-chunk="S3">Zeta last.</div>`;
const ZH_HTML =
    `<div data-chunk="S0">甲一。 乙二。</div>` +
    `<figure data-chunk="F0"><img src="x.png"></figure>` +
    `<div data-chunk="S2">丙三。 丁四。 戊五。</div>` +
    `<div data-chunk="S3">己六。</div>`;

let paneEn!: HTMLElement;
let bodyEn!: HTMLElement;
let bodyZh!: HTMLElement;
let live!: HTMLElement;
let sentsEn!: SentMark[];
let sentsZh!: SentMark[];
let fsm: { kind: string; [k: string]: unknown }[] = [];
let clip = "";
let cur!: Cursor;
let leakSpy!: Mock<(e: Event) => void>;

const press = (key: string, init: KeyboardEventInit = {}) => {
    const t = (document.activeElement ?? document.body) as Element;
    const e = new KeyboardEvent("keydown", {
        key,
        bubbles: true,
        cancelable: true,
        ...init,
    });
    t.dispatchEvent(e);
    return e;
};

beforeEach(() => {
    document.body.innerHTML =
        `<div id="paneEn" class="pane" tabindex="0" data-side="original">` +
        `<div id="bodyEn" class="pane-html-body">${EN_HTML}</div></div>` +
        `<div id="paneZh" class="pane" tabindex="0" data-side="translated">` +
        `<div id="bodyZh" class="pane-html-body">${ZH_HTML}</div></div>` +
        `<div id="srLive" aria-live="polite"></div>`;
    paneEn = document.getElementById("paneEn")!;
    bodyEn = document.getElementById("bodyEn")!;
    bodyZh = document.getElementById("bodyZh")!;
    live = document.getElementById("srLive")!;
    sentsEn = segmentDoc(bodyEn, "en");
    sentsZh = segmentDoc(bodyZh, "zh");
    fsm = [];
    clip = "";
    // jsdom 无 clipboard/scrollIntoView——桩面
    Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: {
            writeText: (t: string) => {
                clip = t;
                return Promise.resolve();
            },
        },
    });
    if (!("scrollIntoView" in Element.prototype))
        Object.defineProperty(Element.prototype, "scrollIntoView", {
            configurable: true,
            value: () => {},
        });
    cur = makeCursor({
        pane: paneEn,
        body: bodyEn,
        sents: sentsEn,
        otherSents: sentsZh,
        live,
        hooks: { act: (kind, d) => fsm.push({ kind, ...(d as object) }) },
    });
    // 模态内按键不透全局——sIP 验证哨（后注册者被挡）
    leakSpy = vi.fn((_e: Event) => {});
    document.addEventListener("keydown", leakSpy);
});

afterEach(() => {
    cur.dispose();
    document.removeEventListener("keydown", leakSpy);
    document.body.innerHTML = "";
});

const mode = () => cur.state.mode;
const idx = () => cur.state.cur;
const says = () => fsm.filter((f) => f.kind === "say").map((f) => f.msg);
const lastSay = () => says().at(-1) as string | undefined;
const sentText = (i: number, all = sentsEn) => sentenceText(document, all, i);

describe("cursor modal (roving)", () => {
    it("v on focused pane enters cursor mode at first visible sentence", () => {
        paneEn.focus();
        press("v");
        expect(mode()).toBe("cursor");
        expect(idx()).toBe(0);
        expect(paneEn.classList.contains("cursor-on")).toBe(true);
        expect(document.activeElement).toBe(sentsEn[0]!.marker);
        expect(lastSay()).toContain("S1/6");
    });
    it("v outside pane does NOT enter; non-pane keys untouched", () => {
        document.body.focus?.();
        const e = new KeyboardEvent("keydown", { key: "v", bubbles: true });
        document.body.dispatchEvent(e); // target=body 不在本 pane
        expect(mode()).toBe("idle");
    });
    it("j/k move sentence granularity; endpoint clamps without wrap", () => {
        paneEn.focus();
        press("v");
        press("j");
        expect(idx()).toBe(1);
        press("k");
        expect(idx()).toBe(0);
        press("k"); // 顶端不环绕
        expect(idx()).toBe(0);
        expect(lastSay()).toContain("S1/6");
    });
    it("ArrowDown/ArrowUp mirror j/k", () => {
        paneEn.focus();
        press("v");
        press("ArrowDown");
        expect(idx()).toBe(1);
        press("ArrowUp");
        expect(idx()).toBe(0);
    });
    it("]/l jumps to next block first sentence; skips empty-sentence figure", () => {
        paneEn.focus();
        press("v");
        press("]"); // S0 → 跳过 F0(无句) → S2 首句
        expect(idx()).toBe(2); // sents: 0,1=S0; 2,3,4=S2; 5=S3
        expect(sentsEn[idx()]!.chunkEl.getAttribute("data-chunk")).toBe("S2");
        press("h"); // 回 S0 首句
        expect(idx()).toBe(0);
        press("l");
        press("l"); // S2 → S3
        expect(sentsEn[idx()]!.chunkEl.getAttribute("data-chunk")).toBe("S3");
    });
    it("Home/End first/last, no wrap", () => {
        paneEn.focus();
        press("v");
        press("End");
        expect(idx()).toBe(5);
        press("End");
        expect(idx()).toBe(5);
        press("Home");
        expect(idx()).toBe(0);
    });
    it("Enter places real Selection on the sentence range", () => {
        paneEn.focus();
        press("v");
        press("j");
        press("Enter");
        expect(mode()).toBe("selected");
        const sel = document.getSelection()!;
        expect(sel.isCollapsed).toBe(false);
        expect(sel.toString().trim()).toBe(sentText(1));
        press("Enter"); // 翻转取消
        expect(mode()).toBe("cursor");
        expect(sel.isCollapsed).toBe(true);
    });
    it("c copies payload = sentenceRange text (clipboard stub)", async () => {
        paneEn.focus();
        press("v");
        press("j");
        press("Enter");
        press("c");
        await Promise.resolve();
        expect(clip).toBe(sentText(1));
        expect(fsm.some((f) => f.kind === "copy" && f.ok === true)).toBe(true);
    });
    it("t swaps payload to other-side same-sid sentence", async () => {
        paneEn.focus();
        press("v");
        press("j"); // S0:1
        press("t");
        await Promise.resolve();
        expect(cur.state.payload?.side).toBe("translated");
        expect(cur.state.payload?.text).toBe(sentText(1, sentsZh));
        press("c");
        await Promise.resolve();
        expect(clip).toBe(sentText(1, sentsZh));
    });
    it("Esc exits to idle + refocuses pane", () => {
        paneEn.focus();
        press("v");
        press("j");
        press("Escape");
        expect(mode()).toBe("idle");
        expect(document.activeElement).toBe(paneEn);
        expect(lastSay()).toBe("cursor off");
    });
    it("Tab exits naturally (no refocus, no trap)", () => {
        paneEn.focus();
        press("v");
        press("j");
        const e = new KeyboardEvent("keydown", {
            key: "Tab",
            bubbles: true,
            cancelable: true,
        });
        (document.activeElement ?? document.body).dispatchEvent(e);
        expect(mode()).toBe("idle");
        expect(e.defaultPrevented).toBe(false); // 不拦——焦点走自然序
    });
    it("re-entry memory: second v restores last cursor", () => {
        paneEn.focus();
        press("v");
        press("j");
        press("j");
        press("j");
        press("Escape");
        paneEn.focus();
        press("v");
        expect(idx()).toBe(3);
    });
    it("markers never create tab stops (tabindex=-1 恒)", () => {
        for (const s of sentsEn) expect(s.marker.tabIndex).toBe(-1);
    });
    it("modal keys are suppressed (sIP) — leakSpy sees nothing modal", () => {
        paneEn.focus();
        press("v"); // v 进门不 sIP（idle 相只 preventDefault）
        leakSpy.mockClear(); // 清掉 v 的记录——模态期才开始断言
        press("j");
        press("Enter");
        press("c");
        press("Escape");
        expect(leakSpy).not.toHaveBeenCalled();
    });
    it("input focus inside modal passes keys through + exits", () => {
        paneEn.focus();
        press("v");
        const inp = document.createElement("input");
        bodyEn.appendChild(inp);
        inp.focus();
        const e = press("j");
        expect(e.defaultPrevented).toBe(false);
        expect(mode()).toBe("idle");
        inp.remove();
    });
    it("live region announces moves (aria-live 覆盖)", () => {
        paneEn.focus();
        press("v");
        press("j");
        expect(live.textContent).toContain("S2/6");
        expect(says().length).toBeGreaterThanOrEqual(2);
    });
});

// ---------------------------------------------------------------- PDF 句游标（SentMapIndex 唯一事实源）

const makeRect = (left: number, top: number, width: number, height: number) =>
    ({
        left,
        top,
        width,
        height,
        right: left + width,
        bottom: top + height,
        x: left,
        y: top,
        toJSON: () => ({}),
    }) as DOMRect;

const noopBus: PdfOverlayEventBus = { on: () => {}, off: () => {} };

function makePdfSideFixture(side: "original" | "translated", pages: number[]) {
    const hostPane = document.createElement("div");
    hostPane.className = "pane pane-pdf";
    hostPane.setAttribute("data-side", side);
    const container = document.createElement("div");
    container.className = "pdf-container";
    container.tabIndex = 0;
    container.getBoundingClientRect = () => makeRect(0, 0, 500, 1000);
    const pageMap = new Map<number, HTMLElement>();
    for (const p of pages) {
        const pg = document.createElement("div");
        pg.className = "page";
        pg.setAttribute("data-page-number", String(p));
        pg.getBoundingClientRect = () => makeRect(0, (p - 1) * 1000, 500, 1000);
        const tl = document.createElement("div");
        tl.className = "textLayer";
        tl.textContent = "should never be segmented";
        pg.appendChild(tl);
        container.appendChild(pg);
        pageMap.set(p, pg);
    }
    hostPane.appendChild(container);
    document.body.appendChild(hostPane);
    const overlay = createPdfSentOverlay({
        eventBus: noopBus,
        viewer: { container },
        pageDiv: (page) => pageMap.get(page),
    });
    return { hostPane, container, pageMap, overlay };
}

const PDF_CHUNKS: DualChunk[] = [
    {
        seq: 10,
        en: "First sentence [[MATH_1]]. Second sentence.",
        zh: "第一句 [[MATH_1]]。第二句。",
        ph: { "[[MATH_1]]": "$x$" },
    },
    {
        seq: 25,
        en: "Sparse block sentence.",
        zh: "稀疏块句子。",
    },
    {
        seq: 100,
        en: "English only sentence.",
        zh: "",
    },
];

const PDF_SENTMAP: SentMap = {
    v: 1,
    beads: [
        {
            s: 10,
            e: [[1, 1000, 1000, 4500, 1400]],
            z: [[1, 1000, 1000, 4500, 1400]],
            eo: [0, 26],
            zo: [0, 15],
        },
        {
            // 仅中文有几何框 → original 侧游标必须跳过此 bead
            s: 10,
            e: [],
            z: [[1, 1000, 1600, 4500, 1900]],
            zo: [15, 19],
        },
        {
            s: 10,
            e: [[1, 1000, 2000, 4500, 2400]],
            z: [[1, 1000, 2000, 4500, 2400]],
            eo: [27, 43],
            zo: [15, 19],
        },
        {
            s: 25,
            e: [[2, 1000, 500, 4500, 900]],
            z: [[2, 1000, 500, 4500, 900]],
            eo: [0, 22],
            zo: [0, 6],
        },
        {
            s: 100,
            e: [[2, 1000, 5000, 4500, 5400]],
            z: [],
            eo: [0, 22],
        },
    ],
};

describe("beadTextOf", () => {
    it("slices eo/zo, clamps bounds, unmasks [[PH]], handles missing span", () => {
        const b0 = PDF_SENTMAP.beads[0]!;
        expect(beadTextOf(b0, "en", PDF_CHUNKS[0])).toBe("First sentence $x$.");
        expect(beadTextOf(b0, "zh", PDF_CHUNKS[0])).toBe("第一句 $x$。");
        expect(beadTextOf({ s: 10, e: [], z: [] }, "en", PDF_CHUNKS[0])).toBe(
            "",
        );
        expect(
            beadTextOf(
                { s: 10, e: [], z: [], eo: [-5, 999] },
                "en",
                PDF_CHUNKS[0],
            ),
        ).toBe("First sentence $x$. Second sentence.");
        expect(beadTextOf(b0, "en", undefined)).toBe("");
    });
});

describe("PDF cursor modal (SentMapIndex)", () => {
    const chunkMap = new Map(PDF_CHUNKS.map((c) => [c.seq, c]));
    let enFix!: ReturnType<typeof makePdfSideFixture>;
    let zhFix!: ReturnType<typeof makePdfSideFixture>;
    let liveEl!: HTMLElement;
    let pdfCur!: Cursor;
    let jumpSpy!: Mock<(pos: Pos, vf?: number) => void>;
    let notifySpy!: Mock<(kind: "info" | "ok" | "err", msg: string) => void>;
    let pdfClip = "";
    let suppressed = false;

    const sendKey = (
        target: Element,
        key: string,
        init: KeyboardEventInit = {},
    ) => {
        const e = new KeyboardEvent("keydown", {
            key,
            bubbles: true,
            cancelable: true,
            ...init,
        });
        target.dispatchEvent(e);
        return e;
    };

    beforeEach(() => {
        document.body.innerHTML = `<div id="srLive" aria-live="polite"></div>`;
        liveEl = document.getElementById("srLive")!;
        enFix = makePdfSideFixture("original", [1, 2]);
        zhFix = makePdfSideFixture("translated", [1, 2]);
        pdfClip = "";
        suppressed = false;
        Object.defineProperty(navigator, "clipboard", {
            configurable: true,
            value: {
                writeText: (txt: string) => {
                    pdfClip = txt;
                    return Promise.resolve();
                },
            },
        });
        jumpSpy = vi.fn();
        notifySpy = vi.fn();
        const index = buildSentMapIndex(PDF_SENTMAP);
        pdfCur = makePdfCursor({
            pane: enFix.container,
            side: "original",
            index,
            overlay: enFix.overlay,
            otherOverlay: () => zhFix.overlay,
            dualChunkOf: (seq) => chunkMap.get(seq),
            pageOf: () => 1,
            jumpPos: jumpSpy,
            live: liveEl,
            capture: true,
            suppressed: () => suppressed,
            onNotify: notifySpy,
        });
    });

    afterEach(() => {
        pdfCur.dispose();
        enFix.overlay.dispose();
        zhFix.overlay.dispose();
        document.body.innerHTML = "";
    });

    it("v enters directly from SentMapIndex with zero .sb DOM scraping", () => {
        enFix.container.focus();
        sendKey(enFix.container, "v");
        expect(pdfCur.state.mode).toBe("cursor");
        expect(pdfCur.state.cur).toBe(0);
        expect(enFix.container.querySelectorAll("i.sb").length).toBe(0);
        expect(
            enFix.pageMap.get(1)!.querySelectorAll(".sa-active").length,
        ).toBe(1);
        expect(liveEl.textContent).toContain("S1/4: First sentence $x$.");
        // 首句已在视口 [0, 1000] 内 → 不触发无谓 jump
        expect(jumpSpy).not.toHaveBeenCalled();
    });

    it("j/k/ArrowDown/ArrowUp/Home/End navigate only beads with rects on this side", () => {
        enFix.container.focus();
        sendKey(enFix.container, "v");
        sendKey(enFix.container, "j");
        expect(pdfCur.state.cur).toBe(1);
        expect(pdfCur.state.payload?.text).toBe("Second sentence.");
        sendKey(enFix.container, "ArrowDown");
        expect(pdfCur.state.cur).toBe(2); // 跳入第 2 页 seq=25 → 触发 jumpPos
        expect(jumpSpy).toHaveBeenCalledWith(
            { page: 2, fraction: 0.05, x: 0.1 },
            0.25,
        );
        sendKey(enFix.container, "ArrowUp");
        expect(pdfCur.state.cur).toBe(1);
        sendKey(enFix.container, "k");
        expect(pdfCur.state.cur).toBe(0);
        sendKey(enFix.container, "k");
        expect(pdfCur.state.cur).toBe(0);
        sendKey(enFix.container, "End");
        expect(pdfCur.state.cur).toBe(3);
        sendKey(enFix.container, "Home");
        expect(pdfCur.state.cur).toBe(0);
    });

    it("]/[ navigate sparse seq chunks (10 -> 25 -> 100 -> 25 -> 10)", () => {
        enFix.container.focus();
        sendKey(enFix.container, "v");
        sendKey(enFix.container, "]");
        expect(pdfCur.state.cur).toBe(2); // seq=25
        sendKey(enFix.container, "]");
        expect(pdfCur.state.cur).toBe(3); // seq=100
        sendKey(enFix.container, "[");
        expect(pdfCur.state.cur).toBe(2); // seq=25
        sendKey(enFix.container, "[");
        expect(pdfCur.state.cur).toBe(0); // seq=10
    });

    it("Enter toggles selected state (hot + flash); Esc clears slots and refocuses", () => {
        enFix.container.focus();
        sendKey(enFix.container, "v");
        sendKey(enFix.container, "Enter");
        expect(pdfCur.state.mode).toBe("selected");
        expect(enFix.pageMap.get(1)!.querySelectorAll(".sa-hot").length).toBe(
            1,
        );
        expect(enFix.pageMap.get(1)!.querySelectorAll(".sa-flash").length).toBe(
            1,
        );
        sendKey(enFix.container, "Enter");
        expect(pdfCur.state.mode).toBe("cursor");
        expect(enFix.pageMap.get(1)!.querySelectorAll(".sa-hot").length).toBe(
            0,
        );
        sendKey(enFix.container, "Enter");
        sendKey(enFix.container, "Escape");
        expect(pdfCur.state.mode).toBe("idle");
        expect(enFix.overlay.hasActive()).toBe(false);
        expect(enFix.pageMap.get(1)!.querySelectorAll(".sa-hot").length).toBe(
            0,
        );
        expect(document.activeElement).toBe(enFix.container);
    });

    it("t peeks peer text + lights peer overlay; c/y copy current payload", async () => {
        enFix.container.focus();
        sendKey(enFix.container, "v");
        sendKey(enFix.container, "t");
        expect(pdfCur.state.payload).toEqual({
            text: "第一句 $x$。",
            side: "translated",
        });
        expect(notifySpy).toHaveBeenCalledWith("info", "第一句 $x$。");
        expect(zhFix.pageMap.get(1)!.querySelectorAll(".sa-peer").length).toBe(
            1,
        );
        sendKey(enFix.container, "y");
        await Promise.resolve();
        expect(pdfClip).toBe("第一句 $x$。");

        // 切到仅英文的 seq=100 → t 提示无对位译文，同时清除上一句 peer 高亮
        sendKey(enFix.container, "End");
        expect(zhFix.pageMap.get(1)!.querySelectorAll(".sa-peer").length).toBe(
            0,
        );
        notifySpy.mockClear();
        sendKey(enFix.container, "t");
        expect(notifySpy).toHaveBeenCalledWith(
            "info",
            t.reader.cursorNoAligned,
        );
        sendKey(enFix.container, "c");
        await Promise.resolve();
        expect(pdfClip).toBe("English only sentence.");
    });

    it("Tab exits naturally; suppressed() lets keys pass through", () => {
        enFix.container.focus();
        sendKey(enFix.container, "v");
        suppressed = true;
        const eSup = sendKey(enFix.container, "j");
        expect(eSup.defaultPrevented).toBe(false);
        expect(pdfCur.state.cur).toBe(0);
        suppressed = false;
        const eTab = sendKey(enFix.container, "Tab");
        expect(eTab.defaultPrevented).toBe(false);
        expect(pdfCur.state.mode).toBe("idle");
    });

    it("firstVisible skips scrolled-out mounted beads and falls back to pageOf", () => {
        enFix.container.getBoundingClientRect = () =>
            makeRect(0, 220, 500, 1000);
        enFix.container.focus();
        sendKey(enFix.container, "v");
        // bead 0 bottom = 140 < 220 → 跳过；bead 2 top = 200, bottom = 240 >= 220 → 命中 idx=1
        expect(pdfCur.state.cur).toBe(1);
        pdfCur.dispose();

        // 模拟虚拟化：page 1 已卸载，page 2 为当前页但未挂载
        const unmountedOverlay = createPdfSentOverlay({
            eventBus: noopBus,
            viewer: { container: enFix.container },
            pageDiv: () => undefined,
        });
        const cur2 = makePdfCursor({
            pane: enFix.container,
            side: "original",
            index: buildSentMapIndex(PDF_SENTMAP),
            overlay: unmountedOverlay,
            pageOf: () => 2,
        });
        try {
            cur2.enter();
            expect(cur2.state.cur).toBe(2); // seq=25 on page 2
        } finally {
            cur2.dispose();
            unmountedOverlay.dispose();
        }
    });
});

describe("createCursorHost PDF SentMapIndex lifecycle", () => {
    it("async sentmapIndex arrival activates PDF cursor without segmentDoc or clobbering idle active slot", () => {
        document.body.innerHTML = `<div id="srLive" aria-live="polite"></div>`;
        const enFix = makePdfSideFixture("original", [1, 2]);
        let curIdx: SentMapIndex | null = null;
        const chunkMap = new Map(PDF_CHUNKS.map((c) => [c.seq, c]));

        const host = createCursorHost({
            bodyOf: () => null,
            paneOf: () => enFix.container,
            pdfOf: (side) =>
                side === "original"
                    ? {
                          pane: enFix.container,
                          overlay: enFix.overlay,
                          pageOf: () => 1,
                      }
                    : null,
            sentmapIndex: () => curIdx,
            dualChunkOf: (seq) => chunkMap.get(seq),
            liveEl: () => document.getElementById("srLive"),
            suppressed: () => false,
        });

        try {
            host.wire("original");
            expect(enFix.container.querySelectorAll("i.sb").length).toBe(0);

            // 模拟异步到达 sentmap.json，且此前用户已鼠标点亮 .sa-active
            enFix.overlay.setSlot("active", [[1, 1000, 1000, 4500, 1400]]);
            curIdx = buildSentMapIndex(PDF_SENTMAP);
            host.syncSentmap();
            expect(enFix.overlay.hasActive()).toBe(true);

            // 按 v 启动游标并切换 sentmapIndex（新索引在激活态下重建并清理旧 active）
            enFix.container.focus();
            enFix.container.dispatchEvent(
                new KeyboardEvent("keydown", {
                    key: "v",
                    bubbles: true,
                    cancelable: true,
                }),
            );
            expect(enFix.overlay.hasActive()).toBe(true);
            curIdx = buildSentMapIndex({
                v: 1,
                beads: PDF_SENTMAP.beads.slice(0, 1),
            });
            host.syncSentmap();
            expect(enFix.overlay.hasActive()).toBe(false);
        } finally {
            host.dispose();
            enFix.overlay.dispose();
            document.body.innerHTML = "";
        }
    });
});
