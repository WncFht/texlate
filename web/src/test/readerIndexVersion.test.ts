// @vitest-environment jsdom
import { createRoot } from "solid-js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type ReaderInfo, type TaskChunksPage } from "../api/client";
import { pollChunkRetranslate } from "../reader/state/terminalActions";
import { createReaderStore } from "../reader/state/readerStore";
import { taskStore } from "../stores/tasks";
import { toast } from "../stores/toastStore";
import { settingsStore } from "../stores/settings";
import { snap } from "./fakes";

function deferred<T>() {
    let resolve!: (value: T) => void;
    const promise = new Promise<T>((res) => {
        resolve = res;
    });
    return { promise, resolve };
}

function metadata(id: string, v: string): ReaderInfo {
    return {
        view: "pdf",
        alignment: { kind: "pages" },
        documents: {
            original: { version: "en", url: "/en", pages: 2 },
            translated: { version: v, url: "/zh?version=" + v, pages: 1 },
        },
        dual_url: api.fileUrl(id, "dual.json", { version: v }),
        sentmap_url: "/sentmap?version=" + v,
    };
}

function dual(v: string) {
    return Response.json({
        version: 1,
        documents: {
            original: { version: "en", pages: 2 },
            translated: { version: v, pages: 1 },
        },
        chunks: [
            { chunk_id: "a", seq: 0, en: "text", zh: v, status: "ok" },
            {
                chunk_id: "b",
                seq: 1,
                en: "other",
                zh: v === "v3" ? v : "v1",
                status: "ok",
            },
        ],
    });
}

let dispose: (() => void) | undefined;
afterEach(() => {
    dispose?.();
    dispose = undefined;
    vi.useRealTimers();
    vi.restoreAllMocks();
});

async function openReader(id: string) {
    vi.spyOn(api, "snapshot").mockResolvedValue(snap(id));
    vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
    vi.spyOn(settingsStore, "refresh").mockResolvedValue(undefined);
    const reader = vi
        .spyOn(api, "reader")
        .mockResolvedValue(metadata(id, "v1"));
    const files = vi.spyOn(api, "files").mockResolvedValue({ artifacts: {} });
    const get = vi
        .spyOn(globalThis, "fetch")
        .mockImplementation(async (url) =>
            String(url).includes("sentmap")
                ? Response.json({ v: 1, beads: [{ s: 1, e: [], z: [] }] })
                : dual("v1"),
        );
    const store = createRoot((d) => {
        dispose = d;
        return createReaderStore({ taskId: () => id });
    });
    await vi.waitFor(() => {
        expect(store.dual()?.chunks?.[0]?.zh).toBe("v1");
        expect(store.sentmapIndex()).not.toBeNull();
    });
    store.setZoom("150%");
    get.mockClear();
    const reload = () =>
        store.loadReader({ preserveReading: true, skipSnapshot: true });
    return { reader, files, get, store, reload };
}

describe("阅读器文档与索引版本一致性", () => {
    it("没有滚动也持久记录阅读，不覆盖页码，版本刷新不重复记入", async () => {
        const id = "t_first_page";
        const put = vi.spyOn(api, "putPosition").mockResolvedValue(undefined);
        const { reload } = await openReader(id);
        expect(put).toHaveBeenCalledWith(
            id,
            { document_version: "v1" },
            { keepalive: true },
        );
        await reload();
        expect(put).toHaveBeenCalledTimes(1);
    });
    it("files 先到只预取，以 reader 的版本为准，迟到的预取不能覆盖新译文", async () => {
        const id = "t_race_files";
        const { reader, files, get, store, reload } = await openReader(id);
        const info = deferred<ReaderInfo>();
        const stale = deferred<Response>();
        reader.mockReturnValueOnce(info.promise);
        files.mockResolvedValueOnce({
            artifacts: {
                dual_json: { sha256: "v1", url: "/dual", created_at: 0 },
            },
        });
        get.mockImplementation(async (url) => {
            if (String(url).includes("sentmap"))
                return Response.json({ v: 1, beads: [{ s: 2, e: [], z: [] }] });
            return String(url).endsWith("v1") ? stale.promise : dual("v2");
        });
        const loading = reload();
        await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(1));
        info.resolve(metadata(id, "v2"));
        await loading;
        stale.resolve(dual("v1"));
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(store.dual()?.chunks?.[0]?.zh).toBe("v2");
        expect(store.sentmap()?.beads[0].s).toBe(2);
        expect(store.zoom()).toBe("150%");
    });

    it("切换文档版本时同步清旧索引，即使请求尚未结束、失败或返回错版", async () => {
        const id = "t_reload_doc";
        const { reader, get, store, reload } = await openReader(id);
        const pending = deferred<Response>();
        reader.mockResolvedValue(metadata(id, "v2"));
        get.mockImplementation(() => pending.promise);
        const loading = reload();
        await vi.waitFor(() =>
            expect(store.info()?.documents.translated?.version).toBe("v2"),
        );
        expect(store.dual()).toBeUndefined();
        expect(store.sentmapIndex()).toBeNull();
        pending.resolve(new Response(null, { status: 409 }));
        await loading;
        expect(store.dual()).toBeNull();
        expect(store.sentmapIndex()).toBeNull();

        const info = metadata(id, "v3");
        delete info.sentmap_url;
        reader.mockResolvedValueOnce(info);
        get.mockResolvedValueOnce(dual("v2"));
        await reload();
        expect(store.dual()).toBeNull();
        expect(store.sentmap()).toBeNull();
    });

    it("同版网络故障可保留当前索引，句图撤销时只清句图", async () => {
        const id = "t_keep_index";
        const { reader, get, store, reload } = await openReader(id);
        get.mockRejectedValue(new Error("offline"));
        await reload();
        expect(store.dual()?.chunks?.[0]?.zh).toBe("v1");
        expect(store.sentmap()?.beads[0].s).toBe(1);
        const info = metadata(id, "v1");
        delete info.sentmap_url;
        reader.mockResolvedValueOnce(info);
        await reload();
        expect(store.sentmap()).toBeNull();
        expect(store.dual()?.chunks?.[0]?.zh).toBe("v1");
    });

    it("PDF 单段重译完成时等发布版 reader，不能把新行写进旧页面", async () => {
        const id = "t_pdf_retx";
        const { reader, get, store } = await openReader(id);
        const info = deferred<ReaderInfo>();
        reader.mockReturnValueOnce(info.promise);
        vi.spyOn(api, "retranslateChunk").mockResolvedValue({
            task_id: id,
            seq: 0,
            status: "queued",
        });
        vi.spyOn(api, "taskChunksSeqs").mockResolvedValue({
            total: 1,
            chunks: [
                {
                    chunk_id: "a",
                    seq: 0,
                    kind: "para",
                    en: "text",
                    zh: "v2",
                    status: "ok",
                },
            ],
        });
        vi.useFakeTimers();
        const updated = store.retranslateChunk(0);
        await vi.advanceTimersByTimeAsync(1600);
        await updated;
        expect(store.dual()?.chunks?.[0]?.zh).toBe("v1");
        expect(store.sentmap()?.beads[0].s).toBe(1);
        vi.useRealTimers();
        get.mockImplementation(async (url) =>
            String(url).includes("sentmap")
                ? Response.json({ v: 1, beads: [{ s: 2, e: [], z: [] }] })
                : dual("v2"),
        );
        info.resolve(metadata(id, "v2"));
        await vi.waitFor(() => {
            expect(store.dual()?.chunks?.[0]?.zh).toBe("v2");
            expect(store.sentmap()?.beads[0].s).toBe(2);
        });
    });
});

describe("单段重译收敛", () => {
    it.each(["pdf", "dom"] as const)(
        "%s 两段并发，首段刷新整个索引后，另一段继续轮询并加载下一版",
        async (view) => {
            const id = "concurrent-" + view;
            const { store, reader, get, reload } = await openReader(id);
            reader.mockResolvedValue({ ...metadata(id, "v1"), view });
            await reload();
            reader.mockClear();
            let version = "v1";
            reader.mockImplementation(async () => ({
                ...metadata(id, version),
                view,
            }));
            get.mockImplementation(async (url) =>
                String(url).includes("sentmap")
                    ? Response.json({ v: 1, beads: [] })
                    : dual(version),
            );
            vi.spyOn(api, "retranslateChunk").mockImplementation(
                async (_, seq) => ({
                    task_id: id,
                    seq,
                    status: "queued",
                }),
            );
            let secondPolls = 0;
            vi.spyOn(api, "taskChunksSeqs").mockImplementation(
                async (_, [seq]) => {
                    if (seq === 0) version = "v2";
                    else if (++secondPolls === 2) version = "v3";
                    return {
                        total: 2,
                        chunks: [
                            {
                                seq,
                                chunk_id: seq === 0 ? "a" : "b",
                                kind: "para",
                                en: "text",
                                zh:
                                    seq === 1 && secondPolls === 1
                                        ? "v1"
                                        : version,
                                status: "ok",
                            },
                        ],
                    };
                },
            );
            vi.useFakeTimers();
            const first = store.retranslateChunk(0);
            const second = store.retranslateChunk(1);
            await vi.advanceTimersByTimeAsync(1600);
            await first;
            expect(store.dual()?.chunks?.[0].zh).toBe("v2");
            expect(store.isRetxPending(1)).toBe(true);
            await vi.advanceTimersByTimeAsync(1600);
            await second;
            expect(reader).toHaveBeenCalledTimes(2);
            expect(store.dual()?.chunks?.[1].zh).toBe("v3");
            expect(store.isRetxPending(1)).toBe(false);
        },
    );

    it("整任务重试后旧响应不应提示成功、重载或清除新轮同段的等待状态", async () => {
        const id = "retx-retry";
        const { store, reader, reload } = await openReader(id);
        const stale = deferred<TaskChunksPage>();
        const success = vi.spyOn(toast, "ok");
        vi.spyOn(taskStore, "watch").mockReturnValue({
            closed: false,
            close: vi.fn(),
        });
        vi.spyOn(api, "retry").mockResolvedValue({
            task_id: id,
            status: "queued",
            events_url: "/events",
        });
        vi.spyOn(api, "retranslateChunk").mockResolvedValue({
            task_id: id,
            seq: 0,
            status: "queued",
        });
        const poll = vi
            .spyOn(api, "taskChunksSeqs")
            .mockReturnValueOnce(stale.promise)
            .mockResolvedValue({ total: 0, chunks: [] });
        vi.useFakeTimers();
        const old = store.retranslateChunk(0);
        await vi.advanceTimersByTimeAsync(1600);
        expect(poll).toHaveBeenCalledTimes(1);
        await store.retry.run();
        expect(store.isRetxPending(0)).toBe(false);
        await reload();
        reader.mockClear();
        const next = store.retranslateChunk(0);
        stale.resolve({
            total: 1,
            chunks: [
                {
                    seq: 0,
                    chunk_id: "a",
                    kind: "para",
                    status: "ok",
                    en: "text",
                    zh: "过期",
                },
            ],
        });
        await old;
        expect(reader).not.toHaveBeenCalled();
        expect(success).not.toHaveBeenCalled();
        expect(store.isRetxPending(0)).toBe(true);
        dispose?.();
        dispose = undefined;
        await vi.advanceTimersByTimeAsync(1600);
        await next;
    });

    it("同文重译提交文档与块身份，收到目标段的发布回执才刷新", async () => {
        const id = "retx-same";
        const { reader, get, store } = await openReader(id);
        reader.mockClear();
        vi.useFakeTimers();
        const key = "X-Texlate-Retranslate-Cursor";
        const headers = { [key]: "1:0:20" };
        const page = {
            total: 2,
            chunks: [
                {
                    seq: 0,
                    chunk_id: "a",
                    kind: "para",
                    en: "text",
                    zh: "v1",
                    status: "ok",
                },
            ],
        };
        get.mockResolvedValueOnce(
            Response.json(
                { task_id: id, seq: 0, status: "queued" },
                { headers, status: 202 },
            ),
        )
            .mockResolvedValueOnce(Response.json(page))
            .mockResolvedValueOnce(Response.json(page, { headers }));
        const pending = store.retranslateChunk(0);
        const url = new URL(String(get.mock.calls[0][0]), document.baseURI);
        expect(url.searchParams.get("chunk_id")).toBe("a");
        expect(url.searchParams.get("dual_version")).toBe("v1");
        await vi.advanceTimersByTimeAsync(1600);
        expect(get.mock.calls[1][1]?.headers).toEqual(headers);
        expect(reader).not.toHaveBeenCalled();
        await vi.advanceTimersByTimeAsync(1600);
        await pending;
        expect(reader).toHaveBeenCalledTimes(1);
    });

    it("回退原文、排队、失败、同序号的不同块均不能报成功", async () => {
        vi.useFakeTimers();
        vi.spyOn(api, "retranslateChunk").mockResolvedValue({
            task_id: "fallback",
            seq: 0,
            status: "queued",
        });
        const statuses = [
            "fallback_orig",
            "pending",
            "failed",
            "ok",
            "ok",
        ] as const;
        let i = 0;
        const fetchRow = vi
            .spyOn(api, "taskChunksSeqs")
            .mockImplementation(async () => {
                const n = i++;
                return {
                    total: 1,
                    chunks: [
                        {
                            seq: 0,
                            kind: "para",
                            chunk_id: n === 3 ? "other" : "a",
                            status: statuses[n],
                            en: "src",
                            zh: n === 4 ? "译文" : "src",
                        },
                    ],
                };
            });
        const result = pollChunkRetranslate({
            taskId: "fallback",
            seq: 0,
            chunkId: "a",
            prevZh: "",
            prevStatus: "fallback_orig",
            pollMs: 100,
            maxPolls: 5,
            alive: () => true,
        });
        await vi.advanceTimersByTimeAsync(500);
        expect((await result)?.zh).toBe("译文");
        expect(fetchRow).toHaveBeenCalledTimes(5);
    });
});
