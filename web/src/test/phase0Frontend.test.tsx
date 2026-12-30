// @vitest-environment jsdom
// Phase 0 前端回归单测：
//   1. GuidePane 快速切篇竞态防串篇 + <Show keyed> 重建 DOM + prefers-reduced-motion
//   2. OptionsForm overrideCount 由 OptRow.isOverridden() 统一派生（含 autoTerms）
//   3. indexBestByArxiv 优先级与同档 updated_at 决胜
//   4. upload.ts 扩展名白名单含 .ltx/.latex/.txt
//   5. ResultViews 不渲染幽灵 stageSeconds/logfix 块；TaskProgress 消费整数 logfix 投影

import { afterEach, describe, expect, it, vi } from "vitest";
import { createSignal } from "solid-js";
import { render } from "solid-js/web";

import { api, type AxOverview } from "../api/client";
import { createHomeOptions } from "../home/options";
import OptionsForm from "../home/OptionsForm";
import { precheckUpload, UPLOAD_EXTS } from "../home/upload";
import { indexBestByArxiv } from "../library";
import { ShareBlock, StatsDetails } from "../reader/chrome/ResultViews";
import TaskProgress from "../reader/chrome/TaskProgress";
import GuidePane from "../reader/panes/GuidePane";
import * as mdMod from "../reader/logic/markdown";
import { t } from "../i18n";
import { snap } from "./fakes";

function deferred<T>() {
    let resolve!: (v: T) => void;
    let reject!: (e: unknown) => void;
    const promise = new Promise<T>((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
});

describe("Phase 0: GuidePane 竞态、keyed 重建与 reduced-motion", () => {
    it("快速切换论文时丢弃过期响应，并以 keyed 隔离标题节点重建", async () => {
        const d1 = deferred<AxOverview>();
        const d2 = deferred<AxOverview>();
        vi.spyOn(api, "discoverOverview").mockImplementation((id) =>
            id === "2401.00001" ? d1.promise : d2.promise,
        );

        const [id, setId] = createSignal("2401.00001");
        const dispose = render(
            () => <GuidePane arxivId={id()} />,
            document.body,
        );

        // 在第一篇未返回前切换到第二篇
        setId("2401.00002");
        d2.resolve({
            available: true,
            title: "Paper Two",
            overview: "## Section Two\n\nBody two.",
        });
        await vi.waitFor(() => {
            expect(document.querySelector(".guide-title")?.textContent).toBe(
                "Paper Two",
            );
        });
        const titleNode2 = document.querySelector(".guide-title");

        // 过期响应迟到：不得覆盖当前篇
        d1.resolve({
            available: true,
            title: "Paper One Stale",
            overview: "## Stale\n\nOld body.",
        });
        await Promise.resolve();
        await Promise.resolve();
        expect(document.querySelector(".guide-title")?.textContent).toBe(
            "Paper Two",
        );

        // 再切回第三篇时 keyed 应重建 DOM 节点而非复用被 KaTeX 变更的旧节点
        const d3 = deferred<AxOverview>();
        vi.spyOn(api, "discoverOverview").mockReturnValueOnce(d3.promise);
        setId("2401.00003");
        d3.resolve({
            available: true,
            title: "Paper Three",
            overview: "## Section Three\n\nBody three.",
        });
        await vi.waitFor(() => {
            expect(document.querySelector(".guide-title")?.textContent).toBe(
                "Paper Three",
            );
        });
        expect(document.querySelector(".guide-title")).not.toBe(titleNode2);
        dispose();
    });

    it("切篇 batch 清空 bodyEl 且 loadMdLibs reject 不产生未处理异常", async () => {
        const mdToHtml = vi.fn((md: string) => `<h2>H</h2><p>${md}</p>`);
        const renderMath = vi.fn();
        const libSpy = vi.spyOn(mdMod, "loadMdLibs").mockResolvedValueOnce({
            mdToHtml,
            renderMath,
        } as unknown as mdMod.MdLibs);
        vi.spyOn(api, "discoverOverview")
            .mockResolvedValueOnce({
                available: true,
                title: "One",
                overview: "body1",
            })
            .mockResolvedValueOnce({
                available: true,
                title: "Two",
                overview: "body2",
            });
        const [id, setId] = createSignal("2401.10001");
        const dispose = render(
            () => <GuidePane arxivId={id()} />,
            document.body,
        );
        await vi.waitFor(() => expect(mdToHtml).toHaveBeenCalledTimes(1));
        expect(mdToHtml).toHaveBeenLastCalledWith("body1");

        // 第二次 loadMdLibs 失败不应炸出 unhandledrejection；且切篇过渡期不对旧脱树节点重跑 mdToHtml
        libSpy.mockRejectedValueOnce(new Error("chunk failed"));
        setId("2401.10002");
        await vi.waitFor(() => expect(mdToHtml).toHaveBeenCalledTimes(2));
        expect(mdToHtml).toHaveBeenLastCalledWith("body2");
        dispose();
    });

    it("TOC 跳转尊重 prefers-reduced-motion", async () => {
        vi.spyOn(api, "discoverOverview").mockResolvedValue({
            available: true,
            title: "Motion Test",
            overview: "## First Heading\n\nContent.",
        });
        vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({ matches: true }));
        const scrollIntoView = vi.fn();
        const origScroll = HTMLElement.prototype.scrollIntoView;
        HTMLElement.prototype.scrollIntoView = scrollIntoView;
        const dispose = render(
            () => <GuidePane arxivId="2401.99999" />,
            document.body,
        );
        try {
            await vi.waitFor(() => {
                expect(
                    document.querySelector(".guide-toc button"),
                ).not.toBeNull();
            });
            (
                document.querySelector(".guide-toc button") as HTMLButtonElement
            ).click();
            expect(scrollIntoView).toHaveBeenCalledWith({
                behavior: "auto",
                block: "start",
            });
        } finally {
            HTMLElement.prototype.scrollIntoView = origScroll;
            dispose();
        }
    });
});

describe("Phase 0: OptionsForm overrideCount 由 defaultValue 派生", () => {
    it("关闭 autoTerms 与切换非空默认项（source/fmAuthor）均计入覆盖项徽标", () => {
        let opts!: ReturnType<typeof createHomeOptions>;
        const dispose = render(() => {
            opts = createHomeOptions();
            return <OptionsForm opts={opts} />;
        }, document.body);
        expect(document.querySelector(".opts-badge")).toBeNull();
        const termsRow = opts.optAdv.find((r) => r.label === t.home.autoTerms)!;
        const srcRow = opts.optAdv.find((r) => r.label === t.home.optSource)!;
        const authorRow = opts.optAdv.find(
            (r) => r.label === t.home.optFmAuthor,
        )!;
        termsRow.set("off");
        srcRow.set("html");
        authorRow.set("on");
        expect(document.querySelector(".opts-badge")?.textContent).toContain(
            "3",
        );
        termsRow.set("on");
        srcRow.set("eprint");
        authorRow.set("off");
        expect(document.querySelector(".opts-badge")).toBeNull();
        dispose();
    });
});

describe("Phase 0: indexBestByArxiv 与上传白名单", () => {
    it("按可读终态 > 在跑 > 败终态，同档 updated_at 最新挑选", () => {
        const rows = [
            snap("t_fail", {
                arxiv_id: "2401.00001v1",
                status: "fault",
                updated_at: 300,
            }),
            snap("t_run_old", {
                arxiv_id: "2401.00001",
                status: "translating",
                updated_at: 100,
            }),
            snap("t_run_new", {
                arxiv_id: "2401.00001v2",
                status: "compiling",
                updated_at: 200,
            }),
            snap("t_done", {
                arxiv_id: "2401.00002v1",
                status: "done",
                updated_at: 10,
            }),
            snap("t_done_fail_later", {
                arxiv_id: "2401.00002v2",
                status: "fault",
                updated_at: 999,
            }),
        ];
        const idx = indexBestByArxiv(rows);
        expect(idx.get("2401.00001")?.task_id).toBe("t_run_new");
        expect(idx.get("2401.00002")?.task_id).toBe("t_done");
    });

    it("UPLOAD_EXTS 接受 .ltx/.latex/.txt", () => {
        for (const ext of ["ltx", "latex", "txt"]) {
            expect(UPLOAD_EXTS).toContain(ext);
            const f = new File(["hello"], `paper.${ext}`);
            expect(precheckUpload(f)).toBeNull();
        }
    });
});

describe("Phase 0: 幽灵统计清除与 TaskProgress logfix 整数投影", () => {
    it("ResultViews 不渲染 stageSeconds 或 logfix 块，保留 fixloop", () => {
        const dispose = render(
            () => (
                <StatsDetails
                    stats={{
                        stageSeconds: { fetch: 1.5, compile: 10 },
                        fixloop: "clean",
                        logfix: {
                            enabled: true,
                            errors: 3,
                            retranslated: 2,
                            fallback: 1,
                        },
                    }}
                />
            ),
            document.body,
        );
        const text = document.body.textContent ?? "";
        expect(text).toContain("clean");
        expect(text).not.toContain(t.reader.statsStage);
        expect(text).not.toContain(t.reader.statsLogfix);
        dispose();
    });

    it("TaskProgress 消费整数投影的 logfix 帧并保留正确数字", () => {
        const dispose = render(
            () => (
                <TaskProgress
                    task={snap("t_lf", { status: "compiling" })}
                    live={{
                        stages: [],
                        chunkItems: [],
                        logs: [],
                        warnings: [],
                        transport: "live",
                        logfix: {
                            phase: "done",
                            enabled: true,
                            errors: 4,
                            retranslated: 3,
                            fallback: 1,
                        },
                    }}
                    title="Logfix Demo"
                    onCancel={() => {}}
                />
            ),
            document.body,
        );
        const note = document.querySelector(".fx-note")?.textContent ?? "";
        expect(note).toContain(`${t.progress.logfixErrors} 4`);
        expect(note).toContain(`${t.progress.logfixRetranslated} 3`);
        expect(note).toContain(`${t.progress.logfixFallback} 1`);
        dispose();
    });

    it("ShareBlock.copyKey 在组件卸载后 resolve 不得调度定时器", async () => {
        const clip = deferred<void>();
        const origClip = navigator.clipboard;
        Object.defineProperty(navigator, "clipboard", {
            configurable: true,
            value: { writeText: vi.fn().mockReturnValue(clip.promise) },
        });
        const timeoutSpy = vi.spyOn(window, "setTimeout");
        const dispose = render(
            () => (
                <ShareBlock
                    when={true}
                    busy={false}
                    result={{ share_key: "sk_test" } as never}
                    error={null}
                    onPack={() => {}}
                />
            ),
            document.body,
        );
        try {
            (
                document.querySelector(".share-copy") as HTMLButtonElement
            ).click();
            dispose();
            clip.resolve();
            await Promise.resolve();
            await Promise.resolve();
            expect(timeoutSpy).not.toHaveBeenCalled();
        } finally {
            Object.defineProperty(navigator, "clipboard", {
                configurable: true,
                value: origClip,
            });
        }
    });
});
