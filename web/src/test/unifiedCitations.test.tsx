// @vitest-environment jsdom
// 统一引用架构回归测试：
//   1. attachHoverCard Esc 焦点恢复（overlayHost 先清 activeCard 再调 onClose(true)）
//   2. pdfCards reactive usagesCount（全页扫描完成前为 undefined，完成后去重）+ aria-label 随 bibIndex 刷新
//   3. CiteCardBody 结构化标题优先（不重复原始文本墙）+ external url ↗
//   4. RefsPanel kept 过滤/星标/.bib 导出/canonArxivKey 去重/三态空文案

import { afterEach, describe, expect, it, vi } from "vitest";
import { createRoot, createSignal } from "solid-js";
import { render } from "solid-js/web";

import { attachHoverCard } from "../reader/cards/PopoverCard";
import { CiteCardBody } from "../reader/cards/CiteCard";
import RefsPanel from "../reader/cards/RefsPanel";
import { createBibIndex, type BibIndex } from "../reader/cite/citations";
import { createCiteTranslate } from "../reader/cite/citeTranslate";
import { usePdfCards } from "../reader/pdf/pdfCards";
import type { PdfDestIndex } from "../reader/pdf/pdfDestIndex";
import type { PdfSession } from "../reader/pdf/pdfSession";
import { createOverlayHost } from "../reader/state/overlayHost";
import { t } from "../i18n";

afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
});

describe("PopoverCard Esc focus restore", () => {
    it("restores focus via overlayHost single owner and marks focus to skip :focus-visible reopen", () => {
        const host = document.createElement("div");
        const trig = document.createElement("a");
        trig.href = "#cite.a";
        trig.tabIndex = 0;
        trig.textContent = "[1]";
        host.appendChild(trig);
        document.body.appendChild(host);

        const cardBtn = document.createElement("button");
        cardBtn.className = "reader-pop";
        document.body.appendChild(cardBtn);

        const onOpenSpy = vi.fn();
        let ctl!: ReturnType<typeof attachHoverCard<{ id: string }>>;
        createRoot((dispose) => {
            const ov = createOverlayHost();
            ctl = attachHoverCard({
                surfaceEl: host,
                hostEl: host,
                cardSel: ".reader-pop",
                focusableInCardSel: ".reader-pop",
                overlay: ov,
                isOpen: () => ov.activeCard()?.kind === "cite",
                resolve: () => ({ key: trig, payload: { id: "a" } }),
                onOpen: onOpenSpy,
                onClose: () => ov.closeCard(false),
            });
            ov.setCard({
                kind: "cite",
                refKey: "a",
                via: "focus",
                triggerEl: trig,
                rect: { left: 0, right: 10, top: 0, bottom: 10 },
                onJump: () => {},
                onDismiss: () => ctl.reset(),
            });
            ctl.markOpened(trig);
            cardBtn.focus();
            expect(document.activeElement).toBe(cardBtn);

            const consumeSpy = vi.spyOn(ov, "consumeRestoredFocus");
            ov.escStack.collapseTop();
            expect(document.activeElement).toBe(trig);
            // attachHoverCard.onFocusIn consumed the restored-focus mark synchronously without reopening
            expect(consumeSpy).toHaveBeenCalledWith(trig);
            expect(consumeSpy.mock.results[0]?.value).toBe(true);
            expect(onOpenSpy).not.toHaveBeenCalled();
            ctl.dispose();
            dispose();
        });
    });
});

describe("pdfCards reactive usagesCount and aria-label refresh", () => {
    it("hides partial count until allAnnotScanned(), then returns deduped count, and refreshes aria-label", async () => {
        const container = document.createElement("div");
        const a = document.createElement("a");
        a.href = "#cite.0@vaswani17";
        a.textContent = "[?]";
        const sec = document.createElement("section");
        sec.className = "linkAnnotation";
        sec.appendChild(a);
        container.appendChild(sec);
        document.body.appendChild(container);

        const [ver, setVer] = createSignal(0);
        const [allDone, setAllDone] = createSignal(false);
        const [bibIdx, setBibIdx] = createSignal<BibIndex | undefined>(
            undefined,
        );
        const destSites = new Map([
            [
                "cite.0@vaswani17",
                [
                    { page: 1, y: 100, frac: 0.2, fx: 0.3 },
                    { page: 1, y: 100, frac: 0.2, fx: 0.3 }, // duplicate overlapping rect
                    { page: 3, y: 200, frac: 0.5, fx: 0.4 },
                ],
            ],
        ]);
        const destIndex = {
            destNames: new Set(["cite.0@vaswani17"]),
            destSites,
            destPos: new Map(),
            destPoint: new Map(),
            seqPageMap: new Map(),
            version: ver,
            allAnnotScanned: allDone,
            scanWindow: () => {},
            scanPage: async () => {},
            resolveDest: async () => null,
            ensureAllPages: async () => {},
            ensureAllDestPoints: async () => {},
            extractSiteContexts: async () => [],
            abort: () => {},
        } as unknown as PdfDestIndex;
        const fakeSession = {
            viewer: { container },
            loaded: () => true,
            eventBus: { on: vi.fn(), off: vi.fn() },
        } as unknown as PdfSession;

        await createRoot(async (dispose) => {
            const ov = createOverlayHost();
            const cards = usePdfCards({
                side: "original",
                session: () => fakeSession,
                paneEl: () => container,
                destIndex,
                pageDiv: () => undefined,
                bibIndex: bibIdx,
                bibSource: () => "bbl",
                overlay: ov,
            });
            await Promise.resolve();
            // Initially aria-label uses fallback (not raw bibkey)
            expect(a.getAttribute("aria-label")).toBe(t.cite.linkFallback);

            // Once bibIndex loads, aria-label updates reactively
            setBibIdx(
                createBibIndex({
                    v: 1,
                    source: "biblatex",
                    has_bib_src: false,
                    entries: [
                        { key: "vaswani17", label: "[7]", text: "Vaswani" },
                    ],
                }),
            );
            await Promise.resolve();
            expect(a.getAttribute("aria-label")).toContain("[7]");

            cards.openCard(a);
            const cur = ov.activeCard();
            expect(cur?.kind).toBe("cite");
            if (cur?.kind !== "cite") throw new Error("expected cite card");
            // Partial scan hides misleading count
            expect(cur.usagesCount?.()).toBeUndefined();

            // Full scan exposes deduped count (2 instead of 3)
            setAllDone(true);
            setVer((v) => v + 1);
            expect(cur.usagesCount?.()).toBe(2);
            dispose();
        });
    });
});

describe("CiteCardBody structured header & url", () => {
    it("renders structured header without duplicating raw text wall and shows URL ↗", () => {
        const host = document.createElement("div");
        document.body.appendChild(host);
        const dispose = render(
            () => (
                <CiteCardBody
                    entry={{
                        key: "k1",
                        order: 1,
                        label: "[1]",
                        text: "RAW WALL OF TEXT",
                        title: "Clean Structured Title",
                        authors: ["Alice", "Bob"],
                        venue: "ICML",
                        year: 2025,
                        url: "https://example.org/project",
                    }}
                    onJump={() => {}}
                />
            ),
            host,
        );
        expect(host.textContent).toContain("Clean Structured Title");
        expect(host.textContent).toContain("Alice, Bob · ICML · 2025");
        expect(host.textContent).not.toContain("RAW WALL OF TEXT");
        const urlLink = host.querySelector<HTMLAnchorElement>(
            'a[href="https://example.org/project"]',
        );
        expect(urlLink?.textContent).toContain("URL");
        dispose();
    });
});

describe("RefsPanel kept tabs, export, dedupe & empty states", () => {
    it("distinguishes empty-none vs empty-kept vs search-empty, exports .bib, and dedupes arXiv IDs", async () => {
        const host = document.createElement("div");
        document.body.appendChild(host);
        const ct = createCiteTranslate({
            hasCredential: () => true,
            listTasks: async () => [],
        });
        const preflightSpy = vi.spyOn(ct, "preflight");

        // 1. Empty bibliography
        const d0 = render(
            () => (
                <RefsPanel
                    entries={[]}
                    keptKeys={() => new Set()}
                    onToggleKeep={() => {}}
                    ct={ct}
                    onClose={() => {}}
                />
            ),
            host,
        );
        expect(host.textContent).toContain(t.citeTran.emptyNone);
        d0();

        // 2. Non-empty with duplicate arXiv ID + kept tab + export link
        const [kept, setKept] = createSignal<ReadonlySet<string>>(new Set());
        const d1 = render(
            () => (
                <RefsPanel
                    entries={[
                        {
                            key: "a1",
                            order: 1,
                            label: "[1]",
                            text: "Alpha",
                            title: "Alpha Paper",
                            arxivId: "2401.00001v1",
                        },
                        {
                            key: "a2",
                            order: 2,
                            label: "[2]",
                            text: "Alpha v2",
                            title: "Alpha Paper Dup",
                            arxivId: "https://arxiv.org/abs/2401.00001v2",
                        },
                    ]}
                    keptKeys={kept}
                    onToggleKeep={(k) =>
                        setKept((prev) => {
                            const n = new Set(prev);
                            if (n.has(k)) n.delete(k);
                            else n.add(k);
                            return n;
                        })
                    }
                    exportBibUrl={(opts) =>
                        opts?.keys?.length
                            ? `/api/task/t1/refs.bib?keys=${opts.keys.join(",")}`
                            : "/api/task/t1/refs.bib?all=1"
                    }
                    ct={ct}
                    onClose={() => {}}
                />
            ),
            host,
        );

        // Export link starts as all=1
        const exportLink = host.querySelector<HTMLAnchorElement>("a[download]");
        expect(exportLink?.getAttribute("href")).toBe(
            "/api/task/t1/refs.bib?all=1",
        );

        // Switching to Kept tab shows emptyKept message
        const tabs = host.querySelectorAll<HTMLButtonElement>('[role="tab"]');
        tabs[1]!.click();
        expect(host.textContent).toContain(t.citeTran.emptyKept);

        // Switch back to All, star first item, then Kept tab shows only a1 and updates export href
        tabs[0]!.click();
        host.querySelector<HTMLButtonElement>(".refs-row-keep")!.click();
        tabs[1]!.click();
        expect(host.textContent).toContain("Alpha Paper");
        expect(host.textContent).not.toContain("Alpha Paper Dup");
        expect(
            host
                .querySelector<HTMLAnchorElement>("a[download]")
                ?.getAttribute("href"),
        ).toBe("/api/task/t1/refs.bib?keys=a1");

        // Translate all dedupes 2401.00001v1 and v2 into 1 item
        const btns = [...host.querySelectorAll<HTMLButtonElement>("button")];
        btns.find((b) =>
            b.textContent?.includes(t.citeTran.translateAll),
        )!.click();
        await Promise.resolve();
        expect(preflightSpy).toHaveBeenCalledTimes(1);
        expect(preflightSpy.mock.calls[0]![0]).toHaveLength(1);
        d1();
    });
});
