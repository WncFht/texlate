// taskStore 单槽 SSE 策略：仅 pin: true（活跃阅读页）独占 SSE（MAX_SSE_TASKS = 1）；
// 非 pin 任务直走共享列表轮询（pollListWanted 一拍 /api/tasks 归并）；
// 终态让位/摘除；resetLive 重订。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    liveSeqWatermark: vi.fn(() => 0),
    snapshot: vi.fn(),
    openTaskEvents: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
    const { clientModuleMock } = await import("./_taskkit");
    return clientModuleMock(importOriginal, mocks, [
        "openTaskEvents",
        "liveSeqWatermark",
    ]);
});

import { type TaskSnapshot } from "../api/client";
import { MAX_SSE_TASKS, POLL_INTERVAL_MS, taskStore } from "../stores/tasks";
import {
    channelOf,
    handlersOf,
    mkChannel,
    mkSnap,
    openedFor,
    trackWatches,
} from "./_taskkit";

const snap = mkSnap();

const used: string[] = [];
trackWatches(used, taskStore);

beforeEach(() => {
    vi.useFakeTimers();
    mocks.tasks.mockReset();
    mocks.snapshot
        .mockReset()
        .mockImplementation((id: string) =>
            Promise.resolve(snap(id, "translating")),
        );
    mocks.openTaskEvents.mockReset().mockImplementation(() => mkChannel());
});

afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
});

describe("taskStore 单槽 SSE 策略（MAX_SSE_TASKS = 1）", () => {
    it("refresh：非 pin 任务绝不开 SSE，全部直走共享列表轮询", async () => {
        mocks.tasks.mockResolvedValue([
            snap("w1", "translating", 50),
            snap("w2", "translating", 40),
            snap("w3", "translating", 30),
            snap("w4", "translating", 20),
            snap("w5", "translating", 10),
        ]);
        used.push("w1", "w2", "w3", "w4", "w5");
        await taskStore.refresh();

        expect(MAX_SSE_TASKS).toBe(1);
        expect(mocks.openTaskEvents).not.toHaveBeenCalled();
        expect(mocks.snapshot).not.toHaveBeenCalled();
        // refresh 一拍 + 共享轮询器立补一拍
        expect(mocks.tasks.mock.calls.length).toBeGreaterThanOrEqual(2);

        mocks.tasks.mockClear();
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
        expect(mocks.tasks).toHaveBeenCalled();
        expect(mocks.snapshot).not.toHaveBeenCalled();
    });

    it("watch（pin）独享 SSE 槽；其他非 pin 任务继续走共享列表轮询", async () => {
        mocks.tasks.mockResolvedValue([
            snap("p1", "translating", 50),
            snap("p2", "translating", 40),
        ]);
        used.push("p1", "p2");
        await taskStore.refresh();
        expect(mocks.openTaskEvents).not.toHaveBeenCalled();

        taskStore.watch("p2"); // reader 聚焦——pin 独享 SSE
        expect(mocks.openTaskEvents).toHaveBeenCalledTimes(1);
        expect(openedFor(mocks)).toEqual(["p2"]);

        mocks.tasks.mockClear();
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
        expect(mocks.tasks).toHaveBeenCalled();
        expect(mocks.snapshot).not.toHaveBeenCalled();
    });

    it("回放旧阶段和译块时保留快照进度与历史明细", async () => {
        const id = "replay";
        mocks.tasks.mockResolvedValue([
            { ...snap(id, "translating"), progress: 57, last_seq: 23 },
        ]);
        used.push(id);
        taskStore.watch(id);
        await taskStore.refresh();
        const h = handlersOf(mocks, 0);
        mocks.liveSeqWatermark.mockReturnValueOnce(8);
        h.stage?.({ stage: "translating", progress: 25, message: "", at: 0 });
        expect(taskStore.task(id)?.progress).toBe(57);
        expect(taskStore.live(id)?.stages).toHaveLength(1);
        mocks.liveSeqWatermark.mockReturnValueOnce(9);
        h.chunk?.({
            done: 1,
            total: 523,
            cached: 0,
            failed: 0,
            items: [{ seq: 0, status: "ok" }],
        });
        expect(taskStore.task(id)?.progress).toBe(57);
        expect(taskStore.live(id)?.chunkItems[0]?.status).toBe("ok");
    });

    it("翻译进度随分块帧推进，迟到的分块不会覆盖编译进度", async () => {
        const id = "progress";
        mocks.tasks.mockResolvedValue([snap(id, "translating", 50)]);
        used.push(id);
        taskStore.watch(id);
        await taskStore.refresh();

        const h = handlersOf(mocks, 0);
        h.stage?.({ stage: "translating", progress: 25, message: "", at: 0 });
        const chunk = {
            done: 235,
            total: 523,
            cached: 0,
            failed: 0,
            items: [],
        };
        h.chunk?.(chunk);
        expect(taskStore.task(id)?.progress).toBe(51);
        h.stage?.({ stage: "compiling", progress: 90, message: "", at: 1 });
        h.chunk?.({ ...chunk, done: 523 });
        expect(taskStore.task(id)?.progress).toBe(90);
    });

    it("done 终态收尾：关流并释放 logs/stages", async () => {
        mocks.tasks.mockResolvedValue([snap("d1", "translating", 50)]);
        used.push("d1");
        taskStore.watch("d1");
        await taskStore.refresh();

        const h = handlersOf(mocks, 0);
        h.log?.({ line: "x" });
        h.stage?.({ stage: "translating", progress: 10, message: "", at: 0 });
        expect(taskStore.live("d1")!.logs).toHaveLength(1);
        expect(taskStore.live("d1")!.stages).toHaveLength(1);

        h.done?.({ status: "done", artifacts: {}, stats: { tokens: 5 } });

        expect(channelOf(mocks, 0).close).toHaveBeenCalled();
        expect(taskStore.task("d1")!.status).toBe("done");
        const live = taskStore.live("d1")!;
        expect(live.done?.stats.tokens).toBe(5);
        expect(live.logs).toEqual([]);
        expect(live.stages).toEqual([]);
    });

    it("轮询任务回终态——摘除观测且停止共享定时器", async () => {
        let q4status: TaskSnapshot["status"] = "translating";
        mocks.tasks.mockImplementation(() =>
            Promise.resolve([snap("q4", q4status, 20)]),
        );
        used.push("q4");
        await taskStore.refresh();

        q4status = "done";
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
        expect(taskStore.task("q4")!.status).toBe("done");

        mocks.tasks.mockClear();
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 2);
        expect(mocks.tasks).not.toHaveBeenCalled();
    });

    it("轮询任务从列表消失——按已删收敛：本地移除且停止观测", async () => {
        const all = [
            snap("r1", "translating", 50),
            snap("r4", "translating", 20),
        ];
        mocks.tasks.mockImplementation(() => Promise.resolve(all));
        used.push("r1", "r4");
        await taskStore.refresh();

        all.length = 1;
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
        expect(taskStore.task("r4")).toBeUndefined();
        expect(taskStore.live("r4")).toBeUndefined();
    });

    it("resetLive：关旧 channel 重订同 task_id（pin=true 重开 SSE）", async () => {
        mocks.tasks.mockResolvedValue([snap("s1", "translating", 50)]);
        used.push("s1");
        taskStore.watch("s1");
        expect(openedFor(mocks)).toEqual(["s1"]);

        taskStore.resetLive("s1");
        expect(channelOf(mocks, 0).close).toHaveBeenCalled();
        expect(mocks.openTaskEvents).toHaveBeenCalledTimes(2);
        expect(openedFor(mocks).at(-1)).toBe("s1");
    });

    it("pin 超窗：第二个 watch 降级 per-task 轮询，close 即摘除观测", async () => {
        mocks.tasks.mockResolvedValue([]);
        used.push("x1", "x2");
        taskStore.watch("x1");
        const ch2 = taskStore.watch("x2");
        expect(mocks.openTaskEvents).toHaveBeenCalledTimes(1);
        expect(openedFor(mocks)).toEqual(["x1"]);
        expect(ch2.closed).toBe(false);
        ch2.close();
        expect(ch2.closed).toBe(true);
    });

    it("watch 幂等：重复调用复用同一句柄", async () => {
        mocks.tasks.mockResolvedValue([snap("m1", "translating", 50)]);
        used.push("m1");
        const a = taskStore.watch("m1");
        const b = taskStore.watch("m1");
        expect(a).toBe(b);
        expect(mocks.openTaskEvents).toHaveBeenCalledTimes(1);
    });

    it("refresh 旧读守卫：行 last_seq 落后于已消费 seq → 现行行不回退", async () => {
        mocks.tasks.mockResolvedValue([
            { ...snap("g1", "translating", 50), progress: 90, last_seq: 50 },
        ]);
        used.push("g1");
        await taskStore.refresh();
        expect(taskStore.task("g1")!.progress).toBe(90);

        mocks.tasks.mockResolvedValue([
            {
                ...snap("g1", "fetching", 10),
                progress: 40,
                last_seq: 30,
            },
        ]);
        await taskStore.refresh();
        expect(taskStore.task("g1")!.status).toBe("translating");
        expect(taskStore.task("g1")!.progress).toBe(90);

        mocks.tasks.mockResolvedValue([
            { ...snap("g1", "translating", 60), progress: 95, last_seq: 60 },
        ]);
        await taskStore.refresh();
        expect(taskStore.task("g1")!.progress).toBe(95);
    });
});

describe("taskStore ensureFresh / patch", () => {
    it("ensureFresh：TTL 内二次调用不重拉；过期再拉", async () => {
        mocks.tasks.mockResolvedValue([]);
        await taskStore.ensureFresh(60_000);
        await taskStore.ensureFresh(60_000);
        expect(mocks.tasks).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(61_000);
        await taskStore.ensureFresh(60_000);
        expect(mocks.tasks).toHaveBeenCalledTimes(2);
    });

    it("patch：显式 undefined 清字段、省略键保留；行引用不变；未知 id 空转", async () => {
        mocks.tasks.mockResolvedValue([snap("pt1", "translating", 50)]);
        used.push("pt1");
        await taskStore.refresh();
        const row = taskStore.task("pt1")!;

        taskStore.patch("pt1", { progress: 77, message: "m1" });
        expect(row.progress).toBe(77);
        expect(row.message).toBe("m1");
        taskStore.patch("pt1", { message: undefined });
        expect(row.message).toBeUndefined();
        expect(row.progress).toBe(77);
        expect(taskStore.task("pt1")).toBe(row);

        taskStore.patch("ghost", { progress: 1 });
        expect(taskStore.task("ghost")).toBeUndefined();
        expect(taskStore.state.tasks).toHaveLength(1);
    });
});
