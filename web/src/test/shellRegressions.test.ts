// @vitest-environment jsdom
// Wave 2A 核心回归测试：
//  1. appendDownloadParam —— 兼容 ?rev=... / #hash / 覆盖既有 download 键
//  2. refsKeepPut —— 幂等 PUT /task/{id}/refs/kept {key, kept}
//  3. readerStore keptKeys —— 跨任务隔离 + 并发 load-merge 保留在途乐观 toggle
//  4. taskTransport —— 3 槽淘汰（local close）绝不毒化 sseDead，让位后可重回 SSE
//  5. createTaskRetry —— batch() 内 resetLive 先于 patch/onAccepted，消灭 Reader 拉旧结果竞态
//  6. settingsStore —— server 形态经 isLocalHealth 跳过 /api/channels 403 并置 serverMode

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    snapshot: vi.fn(),
    retry: vi.fn(),
    refsKept: vi.fn(),
    refsKeepPut: vi.fn(),
    health: vi.fn(),
    getSettings: vi.fn(),
    getChannels: vi.fn(),
    openTaskEvents: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
    const { clientModuleMock } = await import("./_taskkit");
    return clientModuleMock(importOriginal, mocks);
});

import {
    api,
    appendDownloadParam,
    type TaskEventHandlers,
} from "../api/client";
import { createEffect, createRoot, createSignal } from "solid-js";
import { createReaderStore, createTaskRetry } from "../reader/state/readerStore";
import { settingsStore } from "../stores/settings";
import { MAX_SSE_TASKS, taskStore } from "../stores/tasks";
import { downloadItems } from "../taskFiles";
import { mkSnap, openedFor, trackWatches } from "./_taskkit";

const snap = mkSnap();
const used: string[] = [];
trackWatches(used, taskStore);

beforeEach(() => {
    vi.useFakeTimers();
    for (const m of Object.values(mocks)) m.mockReset();
    mocks.tasks.mockResolvedValue([]);
    mocks.snapshot.mockImplementation((id: string) =>
        Promise.resolve(snap(id, "translating")),
    );
});

afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe("appendDownloadParam（URL 安全拼接 download=1）", () => {
    it("无查询串 → 补 ?download=1", () => {
        expect(appendDownloadParam("/api/files/t1/zh.pdf")).toBe(
            "/api/files/t1/zh.pdf?download=1",
        );
    });

    it("已带 ?rev=3 → 拼 &download=1，不产双问号", () => {
        expect(appendDownloadParam("/api/files/t1/zh.pdf?rev=3")).toBe(
            "/api/files/t1/zh.pdf?rev=3&download=1",
        );
    });

    it("保留 #hash 并覆盖既有 download 参数", () => {
        expect(
            appendDownloadParam("/api/files/t1/zh.pdf?rev=2&download=0#p1"),
        ).toBe("/api/files/t1/zh.pdf?rev=2&download=1#p1");
    });

    it("downloadItems 走 appendDownloadParam（兼容 ?rev=... 产物 URL）", () => {
        const items = downloadItems({
            zh_pdf: "/api/files/t1/zh.pdf?rev=4",
        });
        expect(items[0].url).toBe("/api/files/t1/zh.pdf?rev=4&download=1");
    });
});

describe("refsKeepPut 直发契约", () => {
    it("写/删均直发幂等 PUT /api/task/{id}/refs/kept {key, kept}", async () => {
        const fetchMock = vi.fn().mockImplementation(() =>
            Promise.resolve(
                new Response(JSON.stringify({ kept: true }), {
                    status: 200,
                    headers: { "content-type": "application/json" },
                }),
            ),
        );
        vi.stubGlobal("fetch", fetchMock);
        const real =
            await vi.importActual<typeof import("../api/rest")>("../api/rest");

        await real.api.refsKeepPut("t_1", "vaswani/2017", true);
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(fetchMock.mock.calls[0][0]).toBe("/api/task/t_1/refs/kept");
        expect(fetchMock.mock.calls[0][1].method).toBe("PUT");
        expect(JSON.parse(fetchMock.mock.calls[0][1].body as string)).toEqual({
            key: "vaswani/2017",
            kept: true,
        });

        fetchMock.mockClear();
        await real.api.refsKeepPut("t_1", "vaswani/2017", false);
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(fetchMock.mock.calls[0][0]).toBe("/api/task/t_1/refs/kept");
        expect(fetchMock.mock.calls[0][1].method).toBe("PUT");
        expect(JSON.parse(fetchMock.mock.calls[0][1].body as string)).toEqual({
            key: "vaswani/2017",
            kept: false,
        });
    });
});

describe("readerStore keptKeys 隔离与并发 load-merge", () => {
    it("两个 readerStore 实例互不泄漏且 load() 返回时保留先发的乐观 toggle", async () => {
        let resolveLoad!: (v: { keys: string[] }) => void;
        mocks.refsKept
            .mockImplementationOnce(
                () => new Promise((r) => (resolveLoad = r)),
            )
            .mockResolvedValueOnce({ keys: ["b1"] });
        mocks.refsKeepPut.mockResolvedValue(undefined);
        vi.spyOn(api, "reader").mockResolvedValue({
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
            reading: {},
        });
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("taskM", "done"),
        );

        let dA!: () => void;
        let sA!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dA = d;
            sA = createReaderStore({ taskId: () => "taskM" });
        });
        // load 尚未完成前乐观 toggle
        sA.toggleKeep("k2");
        expect(sA.isKept("k2")).toBe(true);

        // 等待 readerStore 启动触发 refsKept 并发请求
        await vi.waitFor(() => expect(mocks.refsKept).toHaveBeenCalledTimes(1));
        resolveLoad({ keys: ["k1"] });
        await vi.waitFor(() => {
            expect(sA.isKept("k1")).toBe(true);
            expect(sA.isKept("k2")).toBe(true);
        });
        dA();

        let dB!: () => void;
        let sB!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dB = d;
            sB = createReaderStore({ taskId: () => "taskB" });
        });
        expect(sB.isKept("k2")).toBe(false);
        expect(sB.keptCount()).toBe(0);
        dB();
    });
});

describe("taskTransport 单槽 SSE 与 local close 不毒化 sseDead", () => {
    it("第 2 个 pin 挤下或 hidden 主动关流（local close）→ 不标 sseDead，恢复后可重回 SSE", async () => {
        mocks.openTaskEvents.mockImplementation(
            (_id: string, h: TaskEventHandlers) => {
                const ch = {
                    closed: false,
                    close: vi.fn(() => {
                        if (!ch.closed) {
                            ch.closed = true;
                            h.transport?.("closed", "local");
                        }
                    }),
                };
                return ch;
            },
        );
        mocks.tasks.mockResolvedValue([snap("e1", "translating", 50)]);
        used.push("e1", "e2");
        await taskStore.refresh();
        // 非 pin 任务不占 SSE
        expect(mocks.openTaskEvents).not.toHaveBeenCalled();
        expect(MAX_SSE_TASKS).toBe(1);

        // watch e1 → 占用唯一 SSE 槽
        taskStore.watch("e1");
        expect(openedFor(mocks)).toEqual(["e1"]);

        // 显式 unwatch（local close）不得触发 probeAfterClose(snapshot)
        taskStore.unwatch("e1");
        expect(mocks.snapshot).not.toHaveBeenCalled();

        // 重新 watch e1 → 未被 sseDead 毒化，立即重回 SSE
        taskStore.watch("e1");
        expect(openedFor(mocks)).toEqual(["e1", "e1"]);
    });
});

describe("createTaskRetry batch() 竞态修复", () => {
    it("resetLive 先于 onAccepted 且在同一 batch() 内：effect 绝不看到旧 live.done 而重拉 Reader", async () => {
        mocks.openTaskEvents.mockImplementation(() => ({
            closed: false,
            close: vi.fn(),
        }));
        mocks.tasks.mockResolvedValue([snap("rt1", "fault", 10)]);
        used.push("rt1");
        await taskStore.refresh();
        // 制造上一轮终态 live.done
        const ch = taskStore.watch("rt1");
        const h = mocks.openTaskEvents.mock.calls.at(
            -1,
        )![1] as TaskEventHandlers;
        h.done?.({
            status: "fault",
            artifacts: { zh_pdf: "/old.pdf" },
            stats: {},
        });
        expect(taskStore.live("rt1")?.done?.status).toBe("fault");

        mocks.retry.mockResolvedValue({
            task_id: "rt1",
            status: "queued",
            events_url: "/api/task/rt1",
        });

        let loadReaderCalls = 0;
        let disposeRoot!: () => void;
        await createRoot(async (dispose) => {
            disposeRoot = dispose;
            const [info, setInfo] = createSignal<{ ok: boolean } | null>({
                ok: true,
            });
            createEffect(() => {
                const done = taskStore.live("rt1")?.done;
                if (done && !info()) loadReaderCalls++;
            });

            const r = createTaskRetry({
                taskId: () => "rt1",
                onAccepted: () => setInfo(null),
            });
            await r.run();
        });
        disposeRoot();
        ch.close();

        expect(loadReaderCalls).toBe(0);
        expect(taskStore.live("rt1")?.done).toBeUndefined();
        expect(taskStore.summary("rt1")?.status).toBe("queued");
        expect(taskStore.summary("rt1")?.stage).toBeUndefined();
        expect(taskStore.summary("rt1")?.message).toBeUndefined();
    });
});

describe("Health 形态判别与 settingsStore serverMode", () => {
    it("health.mode 判别字面量精准区分 local vs server 健康包", () => {
        const local = {
            ok: true,
            mode: "local" as const,
            version: "1.0",
            commit: "abc",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            compilers: {
                babeldoc: true,
                "hjfy-pdflatex": true,
                xelatex: true,
            },
        };
        const server = {
            ok: true,
            mode: "server" as const,
            db: true,
            queue_depth: 2,
        };
        expect(local.mode === "local").toBe(true);
        expect((server as { mode: string }).mode === "local").toBe(false);
    });

    it("server 形态 refresh() 置 serverMode=true、channelsOff=true 且跳过 /api/channels", async () => {
        mocks.health.mockResolvedValueOnce({
            ok: true,
            mode: "server",
            db: true,
            queue_depth: 1,
        });
        mocks.getSettings.mockResolvedValueOnce({ target_lang: "zh-CN" });

        await settingsStore.refresh();

        expect(settingsStore.serverMode()).toBe(true);
        expect(settingsStore.channelsOff()).toBe(true);
        expect(mocks.getChannels).not.toHaveBeenCalled();

        // 切回 local 形态：serverMode 复位并正常拉取 channels
        mocks.health.mockResolvedValueOnce({
            ok: true,
            mode: "local",
            version: "1.0",
            commit: "abc",
            started_at: "2026-01-01T00:00:00Z",
            data_dir: "/tmp",
            compilers: {
                babeldoc: true,
                "hjfy-pdflatex": true,
                xelatex: false,
            },
        });
        mocks.getSettings.mockResolvedValueOnce({ target_lang: "zh-CN" });
        mocks.getChannels.mockResolvedValueOnce({
            channels: [],
            route: { channel_id: "auto", model: "" },
            active_id: "",
            active_model: "",
            cooling: [],
        });

        await settingsStore.refresh();
        expect(settingsStore.serverMode()).toBe(false);
        expect(mocks.getChannels).toHaveBeenCalledTimes(1);
    });

    it("api.taskLatex 走 POST /api/task/{id}/latex", async () => {
        const fetchMock = vi.fn().mockResolvedValue(
            new Response(
                JSON.stringify({
                    latex: "\\section{Intro}",
                    chunks: 1,
                    files: ["main.tex"],
                    mode_used: "sent",
                }),
                {
                    status: 200,
                    headers: { "content-type": "application/json" },
                },
            ),
        );
        vi.stubGlobal("fetch", fetchMock);
        const real =
            await vi.importActual<typeof import("../api/rest")>("../api/rest");

        const res = await real.api.taskLatex("t_abc", {
            seqs: [1, 2],
            mode: "sent",
        });
        expect(res.latex).toBe("\\section{Intro}");
        expect(fetchMock.mock.calls[0][0]).toBe("/api/task/t_abc/latex");
        expect(fetchMock.mock.calls[0][1].method).toBe("POST");
        expect(api.taskLatex).toBeTypeOf("function");
    });
});
