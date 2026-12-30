// fe-live 二轮修复覆盖：
//  M2  unwatch/句柄 close 统一 detach（幂等，轮询路也停）
//  M6  SSE 被服务端终结（transport closed remote）→ 探活定去留，不复活重连循环
//  M8  transport 新态：首连 connecting / 降级 polling
//      resync 帧：清 chunk 派生态 + 拉快照对齐，不降轮询
//  P2  chunk 帧按 seq 增量写 dense 数组（填洞 pending、非法丢弃）

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    snapshot: vi.fn(),
    openTaskEvents: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
    const { clientModuleMock } = await import("./_taskkit");
    return clientModuleMock(importOriginal, mocks);
});

import { ApiError } from "../api/client";
import { POLL_INTERVAL_MS, taskStore } from "../stores/tasks";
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

describe("M2：watch/unwatch 统一 detach（幂等）", () => {
    it("句柄 close() = unwatch：channel 关闭、closed 翻转、重复 close/unwatch 无副作用", () => {
        mocks.tasks.mockResolvedValue([]);
        used.push("u1");
        const h = taskStore.watch("u1");
        h.close();
        expect(h.closed).toBe(true);
        expect(channelOf(mocks, 0).close).toHaveBeenCalled();
        h.close();
        taskStore.unwatch("u1");
    });

    it("槽外轮询任务 unwatch 后不再 tick（轮询路 detach 同语义）", async () => {
        mocks.tasks.mockResolvedValue([]);
        used.push("x1", "x2");
        taskStore.watch("x1");
        const h2 = taskStore.watch("x2"); // 单槽已满 → polling
        await vi.advanceTimersByTimeAsync(0);
        expect(taskStore.live("x2")!.transport).toBe("polling");
        mocks.snapshot.mockClear();
        h2.close();
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 2);
        expect(mocks.snapshot).not.toHaveBeenCalled();
    });
});

describe("M8：transport 状态机", () => {
    it("首连未 open 报 connecting（非 reconnecting）；open 后转 live", () => {
        mocks.tasks.mockResolvedValue([]);
        used.push("c1");
        taskStore.watch("c1");
        expect(taskStore.live("c1")!.transport).toBe("connecting");
        handlersOf(mocks, 0).transport?.("live");
        expect(taskStore.live("c1")!.transport).toBe("live");
    });

    it("槽外 pin 任务 startPoll 报 polling", async () => {
        mocks.tasks.mockResolvedValue([]);
        used.push("p1", "p2");
        taskStore.watch("p1");
        taskStore.watch("p2");
        await vi.advanceTimersByTimeAsync(0);
        expect(taskStore.live("p2")!.transport).toBe("polling");
    });
});

describe("M6：SSE 服务端终结 → 探活定去留，不复活", () => {
    it("closed + 探活 404 → dropTask（行/live 清，rebalance 不重建 channel）", async () => {
        mocks.tasks.mockResolvedValue([snap("g1", "translating", 50)]);
        used.push("g1");
        mocks.snapshot.mockImplementation((id: string) =>
            id === "g1"
                ? Promise.reject(new ApiError(404, "gone"))
                : Promise.resolve(snap(id, "translating")),
        );
        await taskStore.refresh();
        taskStore.watch("g1");
        expect(openedFor(mocks)).toEqual(["g1"]);

        handlersOf(mocks, 0).transport?.("closed", "remote");
        await vi.advanceTimersByTimeAsync(0);
        expect(taskStore.summary("g1")).toBeUndefined();
        expect(taskStore.live("g1")).toBeUndefined();
        expect(openedFor(mocks)).toEqual(["g1"]);

        used.push("g2");
        taskStore.watch("g2");
        expect(openedFor(mocks)).toEqual(["g1", "g2"]);
    });

    it("closed + 探活仍在跑 → pin 降级独轮询（不复活 SSE）", async () => {
        mocks.tasks.mockResolvedValue([snap("a1", "translating", 50)]);
        used.push("a1");
        await taskStore.refresh();
        taskStore.watch("a1");
        handlersOf(mocks, 0).transport?.("closed", "remote");
        await vi.advanceTimersByTimeAsync(0);
        expect(taskStore.live("a1")!.transport).toBe("polling");
        expect(mocks.openTaskEvents).toHaveBeenCalledTimes(1);
        mocks.snapshot.mockClear();
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
        expect(mocks.snapshot).toHaveBeenCalledWith("a1");
    });

    it("closed + 探活终态 → 收敛摘除（不再观测）", async () => {
        mocks.tasks.mockResolvedValue([snap("f1", "translating", 50)]);
        used.push("f1");
        await taskStore.refresh();
        taskStore.watch("f1");
        mocks.snapshot.mockResolvedValue(snap("f1", "done"));
        handlersOf(mocks, 0).transport?.("closed", "remote");
        await vi.advanceTimersByTimeAsync(0);
        expect(taskStore.detail("f1")!.status).toBe("done");
        mocks.snapshot.mockClear();
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 2);
        expect(mocks.snapshot).not.toHaveBeenCalled();
    });

    it("主动 unwatch 触发的 close 不走探活（wanted 先摘）", async () => {
        mocks.tasks.mockResolvedValue([snap("s1", "translating", 50)]);
        used.push("s1");
        taskStore.watch("s1");
        mocks.snapshot.mockClear();
        taskStore.unwatch("s1");
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 2);
        expect(mocks.snapshot).not.toHaveBeenCalled();
    });
});

describe("resync 帧：重放缺口 → 清派生态 + 拉快照对齐", () => {
    it("resync 清空 chunk/chunkItems 并 refetch snapshot；SSE 不降轮询", async () => {
        mocks.tasks.mockResolvedValue([snap("r1", "translating", 50)]);
        used.push("r1");
        taskStore.watch("r1");
        const h = handlersOf(mocks, 0);
        h.chunk?.({
            total: 5,
            done: 4,
            cached: 0,
            failed: 0,
            items: [{ seq: 3, status: "ok" }],
        });
        expect(taskStore.live("r1")!.chunkItems[3]?.status).toBe("ok");

        mocks.snapshot.mockClear();
        h.resync?.();
        expect(taskStore.live("r1")!.chunkItems).toEqual([]);
        expect(taskStore.live("r1")!.chunk).toBeUndefined();
        await vi.advanceTimersByTimeAsync(0);
        expect(mocks.snapshot.mock.calls.map((c) => c[0])).toEqual(["r1"]);
        expect(mocks.openTaskEvents).toHaveBeenCalledTimes(1);
        expect(taskStore.live("r1")!.transport).not.toBe("polling");
    });

    it("resync 后探快照 404 → dropTask", async () => {
        mocks.tasks.mockResolvedValue([snap("r9", "translating", 50)]);
        used.push("r9");
        await taskStore.refresh();
        taskStore.watch("r9");
        mocks.snapshot.mockRejectedValue(new ApiError(404, "gone"));
        handlersOf(mocks, 0).resync?.();
        await vi.advanceTimersByTimeAsync(0);
        expect(taskStore.summary("r9")).toBeUndefined();
    });
});

describe("P2：chunk 帧按 seq 增量写（不再整组重建）", () => {
    it("携带项落位、空洞 pending、非法 seq 丢弃", () => {
        mocks.tasks.mockResolvedValue([]);
        used.push("k1");
        taskStore.watch("k1");
        const h = handlersOf(mocks, 0);
        h.chunk?.({
            total: 4,
            done: 2,
            cached: 0,
            failed: 1,
            items: [
                { seq: 1, status: "ok" },
                { seq: 3, status: "failed" },
                { seq: 99, status: "ok" },
            ],
        });
        const items = taskStore.live("k1")!.chunkItems;
        expect(items).toHaveLength(4);
        expect(items.map((i) => i.status)).toEqual([
            "pending",
            "ok",
            "pending",
            "failed",
        ]);

        h.chunk?.({
            total: 4,
            done: 3,
            cached: 1,
            failed: 1,
            items: [{ seq: 1, status: "fallback_orig" }],
        });
        expect(taskStore.live("k1")!.chunkItems.map((i) => i.status)).toEqual([
            "pending",
            "fallback_orig",
            "pending",
            "failed",
        ]);
    });
});

describe("同一任务重试和重连", () => {
    it.each(["done", "404"])(
        "旧轮 resync 的 %s 和旧句柄不能结束新轮",
        async (result) => {
            const id = "retry-" + result;
            used.push(id);
            taskStore.upsertDetail(snap(id, "translating"));
            const old = taskStore.watch(id);
            if (result === "404")
                mocks.snapshot.mockRejectedValueOnce(new ApiError(404, "gone"));
            else mocks.snapshot.mockResolvedValueOnce(snap(id, "done"));
            handlersOf(mocks, 0).resync?.();
            taskStore.resetLive(id);
            old.close();
            await vi.advanceTimersByTimeAsync(0);
            expect(old.closed).toBe(true);
            expect(channelOf(mocks, 1).closed).toBe(false);
            expect(taskStore.detail(id)?.status).toBe("translating");
            expect(taskStore.live(id)?.done).toBeUndefined();
        },
    );

    it("重试前的列表不得覆盖新轮，其他行仍合并且翻页重复只接收一次", async () => {
        const id = "retry-list";
        used.push(id);
        mocks.tasks.mockResolvedValueOnce([snap(id, "queued")]);
        await taskStore.refresh();
        taskStore.upsertDetail(snap(id, "queued"));
        mocks.tasks.mockResolvedValueOnce([
            snap(id, "done"),
            snap("other", "done"),
            snap("other", "fault"),
        ]);
        const pending = taskStore.refresh();
        taskStore.resetLive(id);
        await pending;
        expect(taskStore.summary(id)?.status).toBe("queued");
        expect(taskStore.detail(id)?.status).toBe("queued");
        expect(taskStore.live(id)?.done).toBeUndefined();
        expect(taskStore.summary("other")?.status).toBe("done");
        expect(taskStore.tasks()).toHaveLength(2);
    });

    it("补快照期间 SSE 已前进，较旧的终态快照不得倒退状态", async () => {
        const id = "resync-progress";
        used.push(id);
        taskStore.watch(id);
        const h = handlersOf(mocks, 0);
        mocks.snapshot.mockResolvedValueOnce({
            ...snap(id, "done"),
            last_seq: 7,
        });
        h.resync?.();
        h.snapshot?.({ ...snap(id, "compiling"), last_seq: 8 });
        await vi.advanceTimersByTimeAsync(0);
        expect(taskStore.detail(id)?.status).toBe("compiling");
        expect(taskStore.live(id)?.done).toBeUndefined();
    });
});
