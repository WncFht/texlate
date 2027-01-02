// @vitest-environment jsdom
// Discover 回归测试（独立模块隔离）：
//  - readDensity 小数回退 3、data-cols 与无死属性 data-dense
//  - cardMeta 在 All time 窗口取 all 而非 last_7_days=0
//  - 非字符串 paperId 搜索命中不崩
//  - 局部缩略图重试恢复（不再全局永久拉黑）与首行 eager / 其余 root=scroller IO
//  - SWR 失败文案展示、page=0 不挂尾部骨架、resetFeed 重置 lastFeedAt
//  - 快搜出错切走再切回自动重试

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "solid-js/web";

const mocks = vi.hoisted(() => ({
    discoverFeed: vi.fn(),
    discoverSearch: vi.fn(),
    tasks: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
    const mod = await importOriginal<typeof import("../api/client")>();
    return {
        ...mod,
        api: {
            ...mod.api,
            discoverFeed: mocks.discoverFeed,
            discoverSearch: mocks.discoverSearch,
            tasks: mocks.tasks,
        },
    };
});

import { FEED_CACHE, writeFeedCache } from "../discover/feed";
import { fmt, t } from "../i18n";

let dispose: (() => void) | undefined;

const loadDiscover = async () => {
    const mod = await import("../pages/Discover");
    return mod.default;
};

beforeEach(() => {
    vi.resetModules();
    document.body.innerHTML = "";
    localStorage.clear();
    sessionStorage.clear();
    mocks.discoverFeed.mockReset().mockResolvedValue({ papers: [] });
    mocks.discoverSearch.mockReset().mockResolvedValue([]);
    mocks.tasks.mockReset().mockResolvedValue([]);
});

afterEach(() => {
    dispose?.();
    dispose = undefined;
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe("Discover 密度、meta、缩略图、SWR 与快搜回归", () => {
    it("readDensity 遇到小数值回退到 3 列且渲染 data-cols=3", async () => {
        sessionStorage.setItem("texlate.discover.cols", "3.7");
        const Discover = await loadDiscover();
        dispose = render(() => Discover(), document.body);
        await vi.waitFor(() => {
            expect(mocks.discoverFeed).toHaveBeenCalledTimes(1);
        });
        const grid = document.body.querySelector(".ax-grid");
        expect(grid?.getAttribute("data-cols")).toBe("3");
        expect(grid?.hasAttribute("data-dense")).toBe(false);
        expect(document.body.querySelector(".ax-den-n")?.textContent).toBe("3");
    });

    it("All time 窗口下 cardMeta 取 visits_count.all 而非 last_7_days=0", async () => {
        mocks.discoverFeed.mockResolvedValue({
            papers: [
                {
                    universal_paper_id: "2501.00010",
                    title: "Classic Paper",
                    metrics: { visits_count: { last_7_days: 0, all: 50000 } },
                },
            ],
        });
        const Discover = await loadDiscover();
        dispose = render(() => Discover(), document.body);
        await vi.waitFor(() => {
            expect(document.body.querySelectorAll(".ax-card").length).toBe(1);
        });
        const allBtn = [
            ...document.body.querySelectorAll<HTMLButtonElement>(".task-chip"),
        ].find((b) => b.textContent === t.discover.intervals.all)!;
        allBtn.click();
        await vi.waitFor(() => {
            expect(mocks.discoverFeed).toHaveBeenCalledTimes(2);
        });
        const meta = document.body.querySelector(".ax-meta")?.textContent ?? "";
        expect(meta).toBe(fmt(t.discover.views, { n: 50000 }));
    });

    it("搜索返回非字符串 paperId 时不抛异常", async () => {
        mocks.discoverSearch.mockResolvedValue([
            {
                paperId: 12345 as unknown as string,
                title: "Weird Hit",
            },
        ]);
        const Discover = await loadDiscover();
        dispose = render(() => Discover(), document.body);
        const inp =
            document.body.querySelector<HTMLInputElement>(".disc-search")!;
        inp.value = "weird";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        await vi.waitFor(
            () => {
                expect(
                    document.body.querySelector(".disc-hit-title")?.textContent,
                ).toBe("Weird Hit");
            },
            { timeout: 1000 },
        );
        expect(
            document.body.querySelector(".disc-hit .ref-task-chip"),
        ).toBeNull();
    });

    it("首行直出 eager，其余走 root=scroller 的 IO，且瞬时坏图重试后可恢复", async () => {
        const ioCalls: Array<{
            opts?: IntersectionObserverInit;
            observed: Element[];
            cb: IntersectionObserverCallback;
        }> = [];
        class FakeIO {
            observed: Element[] = [];
            constructor(
                cb: IntersectionObserverCallback,
                opts?: IntersectionObserverInit,
            ) {
                ioCalls.push({ opts, observed: this.observed, cb });
            }
            observe(el: Element) {
                this.observed.push(el);
            }
            unobserve(el: Element) {
                this.observed = this.observed.filter((x) => x !== el);
            }
            disconnect() {
                this.observed = [];
            }
        }
        vi.stubGlobal("IntersectionObserver", FakeIO);

        const imgUrl = "https://img.test/flaky.png";
        mocks.discoverFeed.mockImplementation(async () => ({
            papers: [
                {
                    universal_paper_id: "2501.00001",
                    title: "P1",
                    image_url: imgUrl,
                },
                {
                    universal_paper_id: "2501.00002",
                    title: "P2",
                    image_url: "https://img.test/p2.png",
                },
                {
                    universal_paper_id: "2501.00003",
                    title: "P3",
                    image_url: "https://img.test/p3.png",
                },
                {
                    universal_paper_id: "2501.00004",
                    title: "P4",
                    image_url: "https://img.test/p4.png",
                },
            ],
        }));
        const Discover = await loadDiscover();
        dispose = render(() => Discover(), document.body);
        await vi.waitFor(() => {
            expect(document.body.querySelectorAll(".ax-card").length).toBe(4);
        });

        const imgs = [
            ...document.body.querySelectorAll<HTMLImageElement>("img.ax-thumb"),
        ];
        // 前 3 张（默认 3 列首行）直接 eager 加载，第 4 张走 IO
        expect(imgs[0]?.getAttribute("src")).toBe(imgUrl);
        expect(imgs[0]?.getAttribute("loading")).toBe("eager");
        expect(imgs[0]?.getAttribute("fetchpriority")).toBe("high");
        expect(imgs[3]?.getAttribute("src")).toBeNull();
        expect(imgs[3]?.getAttribute("data-src")).toBe(
            "https://img.test/p4.png",
        );
        expect(imgs[3]?.getAttribute("loading")).toBeNull();
        expect(imgs[3]?.getAttribute("fetchpriority")).toBe("low");
        expect(ioCalls).toHaveLength(1);
        expect(ioCalls[0]?.opts?.root).toBe(
            document.body.querySelector("main.page.discover"),
        );
        expect(ioCalls[0]?.observed).toEqual([imgs[3]]);

        // 第 1 张图瞬时失败 -> 退回占位；切榜返回新对象后同 URL 可重新渲染
        imgs[0]?.dispatchEvent(new Event("error"));
        await vi.waitFor(() => {
            expect(
                document.body
                    .querySelectorAll(".ax-card")[0]
                    ?.querySelector(".ax-thumb-ph"),
            ).not.toBeNull();
        });
        const viewsBtn = [
            ...document.body.querySelectorAll<HTMLButtonElement>(".task-chip"),
        ].find((b) => b.textContent === t.discover.sorts.views)!;
        viewsBtn.click();
        await vi.waitFor(() => {
            expect(mocks.discoverFeed).toHaveBeenCalledTimes(2);
        });
        expect(
            document.body
                .querySelectorAll(".ax-card")[0]
                ?.querySelector("img.ax-thumb")
                ?.getAttribute("src"),
        ).toBe(imgUrl);
    });

    it("SWR 失败展示错误文案且 page=0 不挂尾部骨架；切回重挂载会重拉", async () => {
        writeFeedCache("Views|7 Days", [
            { universal_paper_id: "2501.00020", title: "Cached View" },
        ]);
        expect(sessionStorage.getItem(FEED_CACHE)).not.toBeNull();

        let rejectViews!: (e: Error) => void;
        mocks.discoverFeed
            .mockResolvedValueOnce({
                papers: [
                    { universal_paper_id: "2501.00001", title: "Hot Paper" },
                ],
            })
            .mockImplementationOnce(
                () =>
                    new Promise((_r, rej) => {
                        rejectViews = rej;
                    }),
            )
            .mockResolvedValueOnce({
                papers: [
                    { universal_paper_id: "2501.00021", title: "Fresh View" },
                ],
            });

        const Discover = await loadDiscover();
        dispose = render(() => Discover(), document.body);
        await vi.waitFor(() => {
            expect(document.body.textContent).toContain("Hot Paper");
        });

        const viewsBtn = [
            ...document.body.querySelectorAll<HTMLButtonElement>(".task-chip"),
        ].find((b) => b.textContent === t.discover.sorts.views)!;
        viewsBtn.click();

        // SWR 后台刷新中（page=0）不挂尾部骨架
        expect(document.body.querySelectorAll(".ax-card").length).toBe(1);
        expect(document.body.querySelectorAll(".ax-skel").length).toBe(0);

        rejectViews(new Error("boom"));
        await vi.waitFor(() => {
            expect(
                document.body.querySelector(".disc-more .form-error")
                    ?.textContent,
            ).toBe(t.discover.failed);
        });
        expect(
            document.body.querySelector(".disc-more button")?.textContent,
        ).toBe(t.discover.retry);

        // 卸载再重挂：resetFeed 已清 lastFeedAt，应自动重拉 Views 而非卡死在失败态
        dispose();
        dispose = render(() => Discover(), document.body);
        await vi.waitFor(() => {
            expect(document.body.textContent).toContain("Fresh View");
        });
        expect(mocks.discoverFeed).toHaveBeenCalledTimes(3);
    });

    it("快搜出错后卸载再返回 Discover 会自动清错重试", async () => {
        mocks.discoverSearch
            .mockRejectedValueOnce(new Error("offline"))
            .mockResolvedValueOnce([
                { paperId: "2501.00099", title: "Recovered Hit" },
            ]);
        const Discover = await loadDiscover();
        dispose = render(() => Discover(), document.body);

        const inp =
            document.body.querySelector<HTMLInputElement>(".disc-search")!;
        inp.value = "recover";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        await vi.waitFor(
            () => {
                expect(
                    document.body.querySelector(".disc-empty")?.textContent,
                ).toBe(t.discover.failed);
            },
            { timeout: 1000 },
        );

        dispose();
        dispose = render(() => Discover(), document.body);
        await vi.waitFor(
            () => {
                expect(
                    document.body.querySelector(".disc-hit-title")?.textContent,
                ).toBe("Recovered Hit");
            },
            { timeout: 1000 },
        );
        expect(mocks.discoverSearch).toHaveBeenCalledTimes(2);
    });
});
