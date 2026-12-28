// @vitest-environment jsdom
// Batch 1 Track 1A 回归测试：
// - Toolbar 三区结构 / 翻页步进 ‹ › / ⋯ 菜单收拢「任务」与活跃圆点
// - HelpOverlay 关闭按钮 × 与完整快捷键清单（含 1/2/3 对齐、C/L/Esc/+/−/0/Shift+右键/V HTML/DOM）
// - commands.ts: cite.alphaxiv 直链打开 + 全部剪贴板命令成功/失败 toast 回执
// - cursor.ts: t 译文预览 / c 复制视觉 toast 回调
// - PdfChrome: hasAnnot() 时 .rail-dot + beforeunload 拦截与清理
// - RefsPanel: 遮罩点击关闭 + >5 条客户端搜索过滤
// - keymap.ts: +/=/−/_/0 缩放快捷键与输入框放行
// - i18n: 英文单复数 *One 键与 retxDone 成功文案

import { afterEach, describe, expect, it, vi } from "vitest";
import { createSignal } from "solid-js";
import { render } from "solid-js/web";

import { paperTheme } from "../theme/preferences";
import Toolbar from "../reader/chrome/Toolbar";
import { HelpOverlay } from "../reader/chrome/ResultViews";
import {
    makeCmdCtx,
    registerCommands,
    Registry,
    type CmdCtx,
    type CmdDeps,
} from "../reader/cmd/commands";
import type { HitCtx } from "../reader/cmd/hitContext";
import { makeCursor, segmentDoc } from "../reader/cmd/cursor";
import { attachReaderKeys } from "../reader/cmd/keymap";
import { PdfSidebar } from "../reader/panes/PdfChrome";
import RefsPanel from "../reader/cards/RefsPanel";
import type { PdfSession } from "../reader/pdf/pdfSession";
import type { CiteTranslate } from "../reader/cite/citeTranslate";
import { t } from "../i18n";
import { t as tEn } from "../i18n/en";

let dispose: (() => void) | undefined;

afterEach(() => {
    dispose?.();
    dispose = undefined;
    document.body.innerHTML = "";
    vi.restoreAllMocks();
});

const baseHit = (): HitCtx => ({
    sel: {
        text: "hello",
        trimmed: "hello",
        inChunk: true,
        chunks: ["0"],
        range: null,
    },
    cite: {
        targetKind: "bib",
        targetExists: true,
        bibkey: "k1",
        entryText: "Author (2024)",
        cardFillable: true,
        arxivId: "2401.00001",
        doi: "10.1000/xyz",
        targetId: "bib.k1",
        targetEl: null,
        anchorEl: null,
    },
    math: {
        tex: "x^2",
        mathml: "<math><msup><mi>x</mi><mn>2</mn></msup></math>",
        el: null,
    },
    sent: { sid: null, bead: null },
    chunk: {
        key: "0",
        intSeq: 1,
        kind: "other",
        el: null,
        counterpartAvail: true,
        pending: false,
        hasText: true,
        hasEn: true,
        hasZh: true,
        zhUntranslated: false,
        hasNontext: false,
        hasPh: false,
    },
    paneSide: "en",
    view: "html",
    caps: {
        discover: true,
        linkScheme: true,
        assist: false,
        navBack: false,
        navFwd: false,
        findInPane: true,
        retx: false,
    },
    target: null,
});

describe("Track 1A: Toolbar 三区结构与翻页步进", () => {
    it("三区布局、无顶层重复「任务」链接、‹/› 翻页按钮边界与回调", () => {
        const onGotoPage = vi.fn();
        dispose = render(
            () => (
                <Toolbar
                    title="A Very Long Paper Title"
                    mode="split"
                    syncing={true}
                    zoom="100%"
                    page={2}
                    numPages={5}
                    downloads={[]}
                    onMode={() => {}}
                    onSync={() => {}}
                    onZoom={() => {}}
                    onGotoPage={onGotoPage}
                    onSwap={() => {}}
                    onRetry={() => {}}
                    onCancel={() => {}}
                />
            ),
            document.body,
        );

        expect(
            document.querySelector(".reader-toolbar .tb-left"),
        ).not.toBeNull();
        expect(
            document.querySelector(".reader-toolbar .tb-center"),
        ).not.toBeNull();
        expect(
            document.querySelector(".reader-toolbar .tb-right"),
        ).not.toBeNull();
        expect(
            document.querySelector('.reader-toolbar > a[href="#/tasks"]'),
        ).toBeNull();

        const prev = document.querySelector<HTMLButtonElement>(
            `button[aria-label="${t.reader.prevPage}"]`,
        )!;
        const next = document.querySelector<HTMLButtonElement>(
            `button[aria-label="${t.reader.nextPage}"]`,
        )!;
        expect(prev.disabled).toBe(false);
        expect(next.disabled).toBe(false);
        prev.click();
        next.click();
        expect(onGotoPage).toHaveBeenNthCalledWith(1, 1);
        expect(onGotoPage).toHaveBeenNthCalledWith(2, 3);
    });

    it("顶栏与 ⋯ 溢出菜单使用 SVG 图标，appearance label 包裹 .tb-menu-label 防竖排", () => {
        dispose = render(
            () => (
                <Toolbar
                    title="Paper"
                    mode="split"
                    syncing={true}
                    zoom="page-width"
                    page={1}
                    numPages={10}
                    downloads={[]}
                    arxivId="2401.00001"
                    onMode={() => {}}
                    onSync={() => {}}
                    onZoom={() => {}}
                    onGotoPage={() => {}}
                    onSwap={() => {}}
                    onRetry={() => {}}
                    onCancel={() => {}}
                    onShare={() => {}}
                    onHelp={() => {}}
                    onRefs={() => {}}
                    refsTotal={3}
                    refsCount={1}
                />
            ),
            document.body,
        );

        // 返回 / 同步 / 对调 / 上下页 / 分享 / 更多均用 SVG Icon，不含旧 Unicode 字符
        for (const label of [
            t.reader.back,
            t.reader.sync,
            t.reader.swap,
            t.reader.prevPage,
            t.reader.nextPage,
            t.reader.share,
            t.reader.more,
        ]) {
            const btn = document.querySelector<HTMLButtonElement>(
                `button[aria-label="${label}"]`,
            );
            expect(btn, label).not.toBeNull();
            expect(
                btn!.querySelector("svg.tx-icon"),
                `${label} svg`,
            ).not.toBeNull();
        }
        expect(
            document.querySelectorAll(".reader-toolbar .tb-sep").length,
        ).toBeGreaterThanOrEqual(2);

        const moreBtn = document.querySelector<HTMLButtonElement>(
            `button[aria-label="${t.reader.more}"]`,
        )!;
        moreBtn.click();
        const menu = document.querySelector(".tb-more-wrap .tb-menu")!;
        expect(menu).not.toBeNull();
        const labels = [
            ...menu.querySelectorAll(".tb-menu-row .tb-menu-label"),
        ].map((el) => el.textContent?.trim());
        expect(labels).toContain(t.reader.appearance);
        expect(labels).toContain(t.reader.zoom);
        expect(
            menu.querySelectorAll("a svg.tx-icon, button svg.tx-icon").length,
        ).toBeGreaterThanOrEqual(4);

        const picker = menu.querySelector<HTMLButtonElement>(
            'button[aria-haspopup="dialog"]',
        )!;
        picker.click();
        const panel = document.querySelector("dialog .paper-dialog")!;
        expect(panel.querySelectorAll(".paper-preview")).toHaveLength(14);
        const original = paperTheme.get();
        try {
            panel
                .querySelector<HTMLInputElement>('input[value="mocha"]')!
                .click();
            expect(paperTheme.get()).toBe("mocha");
            panel.querySelector<HTMLButtonElement>("button")!.click();
            expect(document.querySelector(".paper-dialog")).toBeNull();
            moreBtn.click();
            expect(document.querySelector(".paper-current")?.textContent).toBe(
                "Catppuccin Mocha",
            );
        } finally {
            paperTheme.set(original);
        }
    });

    it("stats 胶囊包裹 .tb-stats-text、桌面下载项包裹 span、guide 模式隐藏翻页与缩放、numPages=0 不写非法 max", () => {
        const [mode, setMode] = createSignal<"split" | "guide">("split");
        const [numPages, setNumPages] = createSignal(0);

        dispose = render(
            () => (
                <Toolbar
                    title="Paper"
                    mode={mode()}
                    syncing={true}
                    zoom="100%"
                    page={1}
                    numPages={numPages()}
                    downloads={[
                        {
                            kind: "dual.pdf",
                            label: "双语 PDF",
                            url: "/dl/dual.pdf",
                        },
                    ]}
                    statsPill="368.7k tok · 61%"
                    onStats={() => {}}
                    onMode={() => {}}
                    onSync={() => {}}
                    onZoom={() => {}}
                    onGotoPage={() => {}}
                    onSwap={() => {}}
                    onRetry={() => {}}
                    onCancel={() => {}}
                />
            ),
            document.body,
        );

        const statsText = document.querySelector<HTMLSpanElement>(
            ".tb-stats > .tb-stats-text",
        );
        expect(statsText?.textContent?.trim()).toBe("368.7k tok · 61%");

        // numPages === 0 时不写非法 max="0"（min=1）
        const pageInput = document.querySelector<HTMLInputElement>(
            ".tb-page input[type='number']",
        )!;
        expect(pageInput.hasAttribute("max")).toBe(false);
        setNumPages(12);
        expect(pageInput.getAttribute("max")).toBe("12");

        // 桌面下载菜单链接文字包裹在 <span> 内，确保 ellipsis 生效
        const dlBtn = document.querySelector<HTMLButtonElement>(
            `button[aria-label="${t.reader.download}"]`,
        )!;
        dlBtn.click();
        const dlSpan = document.querySelector(".tb-menu a > span");
        expect(dlSpan?.textContent?.trim()).toBe("双语 PDF");

        // guide 模式隐藏翻页与缩放控件（含 ⋯ 窄屏菜单内缩放项）
        setMode("guide");
        expect(document.querySelector(".tb-page")).toBeNull();
        expect(
            document.querySelector(`select[aria-label="${t.reader.zoom}"]`),
        ).toBeNull();
        const moreBtn = document.querySelector<HTMLButtonElement>(
            `button[aria-label="${t.reader.more}"]`,
        )!;
        moreBtn.click();
        expect(
            document.querySelector(
                `.tb-more-wrap select[aria-label="${t.reader.zoom}"]`,
            ),
        ).toBeNull();
    });

    it("guide 模式无 onStats/onShare 时无孤立 .tb-sep 或重复 .tb-menu-sep", () => {
        const [downloads, setDownloads] = createSignal<
            { kind: "dual.pdf"; label: string; url: string }[]
        >([]);
        const [withStats, setWithStats] = createSignal(false);

        dispose = render(
            () => (
                <Toolbar
                    title="Paper"
                    mode="guide"
                    syncing={true}
                    zoom="100%"
                    page={1}
                    numPages={10}
                    downloads={downloads()}
                    onStats={withStats() ? () => {} : undefined}
                    onMode={() => {}}
                    onSync={() => {}}
                    onZoom={() => {}}
                    onGotoPage={() => {}}
                    onSwap={() => {}}
                    onRetry={() => {}}
                    onCancel={() => {}}
                />
            ),
            document.body,
        );

        // 无 onStats、无 onShare、无 downloads：桌面无 .tb-sep，窄屏折叠段无 .tb-menu-sep
        expect(
            document.querySelectorAll(".reader-toolbar .tb-sep"),
        ).toHaveLength(0);
        const moreBtn = document.querySelector<HTMLButtonElement>(
            `button[aria-label="${t.reader.more}"]`,
        )!;
        moreBtn.click();
        expect(
            document.querySelectorAll(".tb-menu-narrow .tb-menu-sep"),
        ).toHaveLength(0);

        // 有 downloads 但仍无 onStats/onShare：桌面仍无 .tb-sep，窄屏仅 1 条分隔线（不双画）
        setDownloads([
            { kind: "dual.pdf", label: "双语 PDF", url: "/dl/dual.pdf" },
        ]);
        expect(
            document.querySelectorAll(".reader-toolbar .tb-sep"),
        ).toHaveLength(0);
        expect(
            document.querySelectorAll(".tb-menu-narrow .tb-menu-sep"),
        ).toHaveLength(1);

        // 开启 onStats：桌面恢复 1 条 .tb-sep，窄屏顶部与下载前各 1 条分隔线
        setWithStats(true);
        expect(
            document.querySelectorAll(".reader-toolbar .tb-sep"),
        ).toHaveLength(1);
        expect(
            document.querySelectorAll(".tb-menu-narrow .tb-menu-sep"),
        ).toHaveLength(2);
    });
});

describe("Track 1A: HelpOverlay", () => {
    it("含关闭 × 按钮及完整快捷键说明", () => {
        const onClose = vi.fn();
        dispose = render(
            () => <HelpOverlay open={() => true} onClose={onClose} />,
            document.body,
        );

        const closeBtn = document.querySelector<HTMLButtonElement>(
            ".kbd-help .pop-close",
        );
        expect(closeBtn).not.toBeNull();
        expect(closeBtn!.querySelector("svg.tx-icon")).not.toBeNull();
        expect(closeBtn!.textContent?.trim()).toBe("");
        closeBtn!.click();
        expect(onClose).toHaveBeenCalledTimes(1);

        const text = document.body.textContent ?? "";
        expect(text).toContain(t.reader.helpModes);
        expect(text).toContain(t.reader.helpZoom);
        expect(text).toContain(t.reader.helpCopy);
        expect(text).toContain(t.reader.helpFindSel);
        expect(text).toContain(t.reader.helpEsc);
        expect(text).toContain(t.reader.helpContextMenuKey);
        expect(text).toContain(t.reader.helpCursor);
    });
});

describe("Track 1A: commands.ts alphaxiv 与复制 toast", () => {
    it("cite.alphaxiv 直接 openUrl 跳转且不调 discoverOverview", async () => {
        const reg = registerCommands(new Registry<CmdCtx>());
        const openUrl = vi.fn();
        const discoverOverview = vi.fn();
        const deps: CmdDeps = { openUrl, discoverOverview };

        const ok = await reg.run("cite.alphaxiv", makeCmdCtx(baseHit(), deps));
        expect(ok).toBe(true);
        expect(openUrl).toHaveBeenCalledWith(
            "https://www.alphaxiv.org/abs/2401.00001",
        );
        expect(discoverOverview).not.toHaveBeenCalled();
    });

    it("全部剪贴板命令成功弹 toastOk，失败弹 toastErr", async () => {
        const reg = registerCommands(new Registry<CmdCtx>());
        const copyIds = [
            "sel.copy",
            "sel.copyPair",
            "cite.copy",
            "math.copyMathml",
            "chunk.copySrc",
            "chunk.copyZh",
            "chunk.copyPair",
            "chunk.copyLink",
        ];

        for (const id of copyIds) {
            const toastOk = vi.fn();
            const toastErr = vi.fn();
            const okDeps: CmdDeps = {
                writeText: vi.fn().mockResolvedValue(undefined),
                chunkText: (_k, lang) => (lang === "en" ? "EN" : "ZH"),
                chunkLink: () => "https://example.test/#/reader/t1?seq=1",
                toastOk,
                toastErr,
            };
            await reg.run(id, makeCmdCtx(baseHit(), okDeps));
            expect(toastOk, `${id} ok`).toHaveBeenCalledWith(t.reader.copied);
            expect(toastErr, `${id} ok err`).not.toHaveBeenCalled();

            const toastOk2 = vi.fn();
            const toastErr2 = vi.fn();
            const errDeps: CmdDeps = {
                writeText: vi.fn().mockRejectedValue(new Error("denied")),
                chunkText: (_k, lang) => (lang === "en" ? "EN" : "ZH"),
                chunkLink: () => "https://example.test/#/reader/t1?seq=1",
                toastOk: toastOk2,
                toastErr: toastErr2,
            };
            await reg.run(id, makeCmdCtx(baseHit(), errDeps));
            expect(toastOk2, `${id} fail ok`).not.toHaveBeenCalled();
            expect(toastErr2, `${id} fail`).toHaveBeenCalledWith(
                t.reader.copyLatex.failed,
            );
        }
    });
});

describe("Track 1A: cursor.ts 视觉 toast 反馈", () => {
    it("t 译文预览与 c 复制均触发 onNotify", async () => {
        document.body.innerHTML =
            `<div id="pEn" class="pane" tabindex="0" data-side="original">` +
            `<div id="bEn" class="pane-html-body"><div data-chunk="0">Hello world.</div></div></div>` +
            `<div id="pZh" class="pane" tabindex="0" data-side="translated">` +
            `<div id="bZh" class="pane-html-body"><div data-chunk="0">你好世界。</div></div></div>`;
        const pEn = document.getElementById("pEn")!;
        const bEn = document.getElementById("bEn")!;
        const bZh = document.getElementById("bZh")!;
        const sEn = segmentDoc(bEn, "en");
        const sZh = segmentDoc(bZh, "zh");
        const onNotify = vi.fn();
        Object.defineProperty(navigator, "clipboard", {
            configurable: true,
            value: { writeText: vi.fn().mockResolvedValue(undefined) },
        });
        if (!("scrollIntoView" in Element.prototype)) {
            Object.defineProperty(Element.prototype, "scrollIntoView", {
                configurable: true,
                value: () => {},
            });
        }

        const cur = makeCursor({
            pane: pEn,
            body: bEn,
            sents: sEn,
            otherSents: sZh,
            onNotify,
        });
        try {
            cur.enter();
            pEn.focus();
            sEn[0]!.marker.dispatchEvent(
                new KeyboardEvent("keydown", { key: "t", bubbles: true }),
            );
            expect(onNotify).toHaveBeenCalledWith("info", "你好世界。");

            sEn[0]!.marker.dispatchEvent(
                new KeyboardEvent("keydown", { key: "c", bubbles: true }),
            );
            await Promise.resolve();
            expect(onNotify).toHaveBeenCalledWith(
                "ok",
                expect.stringContaining("5"),
            );
        } finally {
            cur.dispose();
        }
    });
});

describe("Track 1A: PdfChrome 未保存批注保护", () => {
    it("hasAnnot() 为真时显示圆点并挂载 beforeunload，清零后自动移除", () => {
        const [dirty, setDirty] = createSignal(false);
        const fakeSession = {
            outline: () => null,
            attachments: () => [],
            numPages: () => 1,
            pageNumber: () => 1,
            annotationEditorMode: () => 0,
            setAnnotationEditorMode: vi.fn(),
            hasAnnot: dirty,
            meta: () => ({ filename: "a.pdf" }),
            saveAnnotated: vi.fn(),
        } as unknown as PdfSession;

        dispose = render(
            () => (
                <PdfSidebar
                    session={() => fakeSession}
                    onOpenFind={() => {}}
                    onToggleInfo={() => {}}
                />
            ),
            document.body,
        );

        expect(document.querySelector(".rail-dot")).toBeNull();
        const evClean = new Event("beforeunload", { cancelable: true });
        window.dispatchEvent(evClean);
        expect(evClean.defaultPrevented).toBe(false);

        setDirty(true);
        expect(
            document.querySelector(".rail-btn.has-annot .rail-dot"),
        ).not.toBeNull();
        const evDirty = new Event("beforeunload", { cancelable: true });
        window.dispatchEvent(evDirty);
        expect(evDirty.defaultPrevented).toBe(true);

        setDirty(false);
        expect(document.querySelector(".rail-dot")).toBeNull();
        const evCleared = new Event("beforeunload", { cancelable: true });
        window.dispatchEvent(evCleared);
        expect(evCleared.defaultPrevented).toBe(false);
    });
});

describe("Track 1A: RefsPanel 遮罩关闭与搜索过滤", () => {
    const fakeCt = {
        setAuthHost: vi.fn(),
        submit: vi.fn(),
        preflight: vi.fn(),
        submitAll: vi.fn(),
    } as unknown as CiteTranslate;

    it("点击 .refs-backdrop 关闭抽屉，>5 条显示搜索框并过滤结果", () => {
        const onClose = vi.fn();
        const entries = Array.from({ length: 6 }, (_, i) => ({
            key: `k${i}`,
            label: `[${i + 1}]`,
            text: i === 2 ? "Attention Is All You Need" : `Paper number ${i}`,
            order: i + 1,
        }));

        dispose = render(
            () => <RefsPanel entries={entries} ct={fakeCt} onClose={onClose} />,
            document.body,
        );

        const search = document.querySelector<HTMLInputElement>(
            ".refs-panel-search input",
        );
        expect(search).not.toBeNull();
        search!.value = "attention";
        search!.dispatchEvent(new Event("input", { bubbles: true }));
        expect(document.querySelectorAll(".refs-row")).toHaveLength(1);

        search!.value = "no-such-paper";
        search!.dispatchEvent(new Event("input", { bubbles: true }));
        expect(document.querySelectorAll(".refs-row")).toHaveLength(0);
        expect(document.querySelector(".refs-empty")).not.toBeNull();

        const refsClose = document.querySelector<HTMLButtonElement>(
            ".refs-panel-head .pop-close",
        );
        expect(refsClose).not.toBeNull();
        expect(refsClose!.querySelector("svg.tx-icon")).not.toBeNull();
        expect(refsClose!.textContent?.trim()).toBe("");

        document
            .querySelector<HTMLElement>(".refs-backdrop")!
            .dispatchEvent(new MouseEvent("click", { bubbles: true }));
        expect(onClose).toHaveBeenCalledTimes(1);
    });
});

describe("Track 1A: keymap 缩放键与 i18n 单复数", () => {
    it("+/=/-/_/0 触发缩放动作，输入框内放行", () => {
        const acts: string[] = [];
        const keys = attachReaderKeys({
            act: (_k, d) => acts.push((d as { action: string }).action),
        });
        try {
            for (const key of ["+", "=", "-", "_", "0"]) {
                document.body.dispatchEvent(
                    new KeyboardEvent("keydown", { key, bubbles: true }),
                );
            }
            expect(acts).toEqual([
                "zoom:+",
                "zoom:+",
                "zoom:-",
                "zoom:-",
                "zoom:reset",
            ]);

            acts.length = 0;
            const inp = document.createElement("input");
            document.body.appendChild(inp);
            inp.dispatchEvent(
                new KeyboardEvent("keydown", { key: "+", bubbles: true }),
            );
            expect(acts).toEqual(["pass"]);
        } finally {
            keys.dispose();
        }
    });

    it("英文单复数键与 retxDone 成功说明就绪", () => {
        expect(tEn.home.activeLineOne).toBe("{n} task in progress");
        expect(tEn.home.purgeNOne).toBe("{n} item");
        expect(tEn.home.purgeDoOne).toBe("Delete {n} item");
        expect(tEn.home.purgeDoneOne).toBe("Deleted {n} item");
        expect(tEn.cite.citedByOne).toBe("{n} citation");
        expect(tEn.citeTran.failedChunksOne).toBe("{n} chunk failed");
        expect(tEn.usages.countOne).toBe("{n} usage");
        expect(tEn.live.retxDone).toBe("Passage retranslated");
    });
});
