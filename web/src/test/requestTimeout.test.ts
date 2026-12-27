// M7：request() 默认 AbortSignal.timeout(15s)——防 health/snapshot 裸挂。
// init?.signal 覆盖臂在 request()/xhrRequest() 内部接线，但 api.* 公开面
// 无任一方法透传 init——现状全量调用都吃默认超时（结构验证：spy
// AbortSignal.timeout 的调用与否）。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, REQUEST_TIMEOUT_MS } from "../api/client";

const fetchMock = vi.fn();

beforeEach(() => {
    fetchMock.mockReset().mockResolvedValue({
        ok: true,
        status: 200,
        headers: { get: () => "application/json" },
        json: () => Promise.resolve({ ok: true }),
        text: () => Promise.resolve(""),
    });
    vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe("request 默认超时（M7）", () => {
    it("默认带 AbortSignal.timeout(REQUEST_TIMEOUT_MS)", async () => {
        const spy = vi.spyOn(AbortSignal, "timeout");
        await api.health();
        expect(REQUEST_TIMEOUT_MS).toBe(15_000);
        expect(spy).toHaveBeenCalledWith(15_000);
        const init = fetchMock.mock.calls[0][1] as RequestInit;
        expect(init.signal).toBeInstanceOf(AbortSignal);
    });

    it("所有 REST 端点共享同一默认超时（tasks 列表亦带 signal）", async () => {
        await api.tasks();
        const init = fetchMock.mock.calls[0][1] as RequestInit;
        expect(init.signal).toBeInstanceOf(AbortSignal);
    });
});

describe("任务列表分页", () => {
    it("服务端返回短页但 total 未到，按实际收到的行数继续请求", async () => {
        fetchMock
            .mockResolvedValueOnce(
                Response.json({
                    tasks: [{ task_id: "a" }, { task_id: "b" }],
                    total: 3,
                }),
            )
            .mockResolvedValueOnce(
                Response.json({
                    tasks: [{ task_id: "c" }],
                    total: 3,
                }),
            );
        expect((await api.tasks()).map((row) => row.task_id)).toEqual([
            "a",
            "b",
            "c",
        ]);
        expect(fetchMock.mock.calls[1][0]).toContain("offset=2");
    });

    it("中途空页不提交截断列表", async () => {
        fetchMock
            .mockResolvedValueOnce(
                Response.json({
                    tasks: [{ task_id: "a" }],
                    total: 2,
                }),
            )
            .mockResolvedValueOnce(Response.json({ tasks: [], total: 2 }));
        await expect(api.tasks()).rejects.toThrow("Incomplete task list");
    });
});
