// @vitest-environment jsdom
import { createRoot } from "solid-js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type ReaderInfo } from "../api/client";
import { createReaderStore } from "../reader/state/readerStore";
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
        chunks: [{ seq: 0, en: "text", zh: v, status: "ok" }],
    });
}

let dispose: () => void;
afterEach(() => {
    dispose();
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
