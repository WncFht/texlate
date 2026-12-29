// @vitest-environment jsdom
// Track 2B 回归与性能契约测试：
//   1. readerStore.loadReader() 双流并行无瀑布（info 不等 files/dual.json；preserveReading 不闪 dual；boot 命中缓存终态并行）
//   2. readerStore refsSig 稳定性（单段重译不清空 refMeta、不重打 POST /api/refs/lookup）
//   3. HtmlPane buildCiteUsageMapCached WeakMap 缓存（500 段仅重解析变动 1 段）
//   4. taskStore / mergeRichTask：error.message 防截断保护、pollListWanted 单批归并保引用、taskByArxiv O(1) 索引
//   5. home/health fetchHealthShared 并发去重（finally 释放，绝不永久缓存失败）
//   6. App.tsx prefetchReader 幂等按需预取

import { afterEach, describe, expect, it, vi } from "vitest";
import { createRoot } from "solid-js";

import {
    api,
    ApiError,
    type DualChunk,
    type ReaderInfo,
    type TaskSnapshot,
} from "../api/client";
import { createHomeHealth, fetchHealthShared } from "../home/health";
import { buildCiteUsageMapCached } from "../reader/panes/HtmlPane";
import { createReaderStore, mergeRichTask } from "../reader/state/readerStore";
import { settingsStore } from "../stores/settings";
import { mergeTaskError, POLL_INTERVAL_MS, taskStore } from "../stores/tasks";
import { snap } from "./fakes";

const localHealth = {
    ok: true,
    version: "1.0",
    commit: "abc",
    started_at: "2026-01-01T00:00:00Z",
    data_dir: "/tmp",
    compilers: { babeldoc: true, "hjfy-pdflatex": true, xelatex: true },
};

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
    vi.useRealTimers();
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
});

describe("1. readerStore 并发装载与懒拉 manifest", () => {
    it("启动期不再急切请求 api.files；reader 返回 dual_url 即直拉 dual.json，ensureManifest() 按需懒拉", async () => {
        const readerDef = deferred<ReaderInfo>();
        const filesDef = deferred<{
            artifacts: Record<string, { sha256?: string; url: string }>;
        }>();
        const dualDef = deferred<Response>();

        const readerSpy = vi
            .spyOn(api, "reader")
            .mockReturnValue(readerDef.promise);
        const filesSpy = vi
            .spyOn(api, "files")
            .mockReturnValue(filesDef.promise as never);
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_par", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        const settingsSpy = vi
            .spyOn(settingsStore, "refresh")
            .mockResolvedValue(undefined);
        vi.spyOn(globalThis, "fetch").mockReturnValue(dualDef.promise);

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_par" });
        });

        // 冷启动仅发出 api.snapshot / api.reader，不打冗余 api.files 或 settings.refresh
        expect(readerSpy).toHaveBeenCalledTimes(1);
        expect(filesSpy).not.toHaveBeenCalled();
        expect(settingsSpy).not.toHaveBeenCalled();

        // reader 返回后 info / reading 立即生效，并直接按 dual_url 拉取 dual.json
        readerDef.resolve({
            view: "pdf",
            alignment: { kind: "pages" },
            documents: {
                original: { url: "/en.pdf", version: "v1", pages: 2 },
                translated: { url: "/zh.pdf", version: "v1", pages: 2 },
            },
            dual_url: "/api/files/t_par/dual.json?version=abc123",
            reading: { mode: "translated", zoom: "125%", sync: false },
        });
        await vi.waitFor(() => {
            expect(store.info()?.view).toBe("pdf");
            expect(store.mode()).toBe("translated");
            expect(store.zoom()).toBe("125%");
            expect(store.syncing()).toBe(false);
        });
        // PDF 视图在首屏落地（pdfSettled）前不拉 dual.json，避免抢占连接池
        expect(store.dual()).toBeUndefined();
        expect(globalThis.fetch).not.toHaveBeenCalled();
        store.setPdfSettled(true);
        await vi.waitFor(() =>
            expect(globalThis.fetch).toHaveBeenCalledTimes(1),
        );
        expect(String(vi.mocked(globalThis.fetch).mock.calls[0][0])).toContain(
            "abc123",
        );
        dualDef.resolve(
            new Response(
                JSON.stringify({
                    chunks: [{ seq: 0, en: "hello", zh: "你好", status: "ok" }],
                }),
                { status: 200 },
            ),
        );
        await vi.waitFor(() =>
            expect(store.dual()?.chunks?.[0]?.zh).toBe("你好"),
        );
        expect(readerSpy).toHaveBeenCalledTimes(1);
        expect(filesSpy).not.toHaveBeenCalled();

        // 打开下载菜单时按需懒拉 api.files，且幂等去重
        store.ensureManifest();
        store.ensureManifest();
        expect(filesSpy).toHaveBeenCalledTimes(1);
        filesDef.resolve({
            artifacts: { dual_json: { sha256: "abc123", url: "/dual.json" } },
        });
        await vi.waitFor(() =>
            expect(store.manifest()?.artifacts["dual_json"]?.sha256).toBe(
                "abc123",
            ),
        );

        dispose();
    });

    it("冷启动 /api/tasks 先于 snapshot 返回时认领在途 reader 请求，不重复发第 2 次 api.reader", async () => {
        const snapDef = deferred<TaskSnapshot>();
        const readerDef = deferred<ReaderInfo>();
        vi.spyOn(api, "snapshot").mockReturnValue(snapDef.promise);
        const readerSpy = vi
            .spyOn(api, "reader")
            .mockReturnValue(readerDef.promise);
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(globalThis, "fetch").mockResolvedValue(
            new Response(JSON.stringify({ chunks: [] }), { status: 200 }),
        );

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_dedup_boot" });
        });
        expect(readerSpy).toHaveBeenCalledTimes(1);

        // 模拟 App.tsx 的 /api/tasks 先行返回终态快照
        taskStore.upsert(
            snap("t_dedup_boot", { status: "done", published_rev: 1 }),
        );
        await Promise.resolve();
        expect(readerSpy).toHaveBeenCalledTimes(1);

        readerDef.resolve({
            view: "pdf",
            alignment: { kind: "pages" },
            documents: {},
            dual_url: "/api/files/t_dedup_boot/dual.json?version=v1",
        });
        snapDef.resolve(
            snap("t_dedup_boot", { status: "done", published_rev: 1 }),
        );
        await vi.waitFor(() => expect(store.info()?.view).toBe("pdf"));
        expect(readerSpy).toHaveBeenCalledTimes(1);
        dispose();
    });

    it("preserveReading 重载失败时保留既有 dual，首载失败时落 null 防卡 loading", async () => {
        vi.spyOn(api, "reader").mockImplementation(async () => ({
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
            reading: { mode: "original", zoom: "75%" },
        }));
        vi.spyOn(api, "files").mockResolvedValue({ artifacts: {} } as never);
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_keep_dual", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(settingsStore, "refresh").mockResolvedValue(undefined);
        const fetchSpy = vi
            .spyOn(globalThis, "fetch")
            .mockResolvedValueOnce(
                new Response(
                    JSON.stringify({
                        chunks: [{ seq: 0, en: "a", zh: "甲", status: "ok" }],
                    }),
                    { status: 200 },
                ),
            )
            .mockRejectedValueOnce(new Error("dual transient error"));

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_keep_dual" });
        });

        await store.loadReader({
            preserveReading: false,
            revKey: "rev:1:done",
            skipSnapshot: true,
        });
        await vi.waitFor(() =>
            expect(store.dual()?.chunks?.[0]?.zh).toBe("甲"),
        );

        store.setMode("split");
        await store.loadReader({
            preserveReading: true,
            revKey: "rev:2:done",
            skipSnapshot: true,
        });
        await vi.waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2));
        // 既有 dual 不被清空，阅读模式也保留
        expect(store.dual()?.chunks?.[0]?.zh).toBe("甲");
        expect(store.mode()).toBe("split");
        dispose();

        // 首载失败 → dual 落 null
        vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(
            new Error("missing"),
        );
        let dispose2!: () => void;
        let store2!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose2 = d;
            store2 = createReaderStore({ taskId: () => "t_fail_dual" });
        });
        await store2.loadReader({
            preserveReading: false,
            revKey: "rev:1:done",
            skipSnapshot: true,
        });
        await vi.waitFor(() => expect(store2.dual()).toBeNull());
        dispose2();
    });

    it("boot() 命中已缓存终态任务时直接并行拉 reader/snapshot，不打冗余 api.files", async () => {
        taskStore.upsert(
            snap("t_cached_done", { status: "done", published_rev: 3 }),
        );
        const snapDef = deferred<TaskSnapshot>();
        vi.spyOn(api, "snapshot").mockReturnValue(snapDef.promise);
        const readerSpy = vi.spyOn(api, "reader").mockResolvedValue({
            view: "pdf",
            alignment: { kind: "pages" },
            documents: {},
        });
        const filesSpy = vi
            .spyOn(api, "files")
            .mockResolvedValue({ artifacts: {} } as never);
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(globalThis, "fetch").mockResolvedValue(
            new Response(null, { status: 404 }),
        );

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_cached_done" });
        });

        // snapshot 尚未返回，reader 已经发出，且未急切拉 api.files
        await vi.waitFor(() => {
            expect(readerSpy).toHaveBeenCalledTimes(1);
            expect(filesSpy).not.toHaveBeenCalled();
            expect(store.info()?.view).toBe("pdf");
        });

        snapDef.resolve(
            snap("t_cached_done", { status: "done", published_rev: 3 }),
        );
        dispose();
    });

    it("冷启动未命中缓存时并行拉 snapshot/reader；非终态且 reader 报错时不置 fatal 并进入 watch", async () => {
        const snapDef = deferred<TaskSnapshot>();
        vi.spyOn(api, "snapshot").mockReturnValue(snapDef.promise);
        const readerSpy = vi
            .spyOn(api, "reader")
            .mockRejectedValue(new Error("no reader"));
        const filesSpy = vi
            .spyOn(api, "files")
            .mockResolvedValue({ artifacts: {} } as never);
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        const watchSpy = vi
            .spyOn(taskStore, "watch")
            .mockReturnValue({ close: vi.fn(), closed: false });

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_cold_active" });
        });

        expect(readerSpy).toHaveBeenCalledTimes(1);
        expect(filesSpy).not.toHaveBeenCalled();

        snapDef.resolve(
            snap("t_cold_active", { status: "translating", progress: 20 }),
        );
        await vi.waitFor(() => {
            expect(store.task()?.status).toBe("translating");
            expect(watchSpy).toHaveBeenCalledWith("t_cold_active");
        });
        expect(store.fatal()).toBe("");
        expect(store.info()).toBeNull();
        expect(store.readerGone()).toBe(false);

        dispose();
    });

    it("streamA 404 但 freshSnap 显示重跑非终态时：不误判 readerGone、不落过期 manifest 并恢复 watch", async () => {
        taskStore.upsert(
            snap("t_rerun_404", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "reader").mockRejectedValue(
            new ApiError(404, "not ready"),
        );
        vi.spyOn(api, "files").mockResolvedValue({
            artifacts: { zh_pdf: { sha256: "stale", url: "/stale.pdf" } },
        } as never);
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_rerun_404", {
                status: "translating",
                published_rev: 1,
                last_seq: 5,
            }),
        );
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(settingsStore, "refresh").mockResolvedValue(undefined);
        vi.spyOn(globalThis, "fetch").mockResolvedValue(
            new Response(null, { status: 404 }),
        );
        const watchSpy = vi
            .spyOn(taskStore, "watch")
            .mockReturnValue({ close: vi.fn(), closed: false });

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_rerun_404" });
        });

        // onMount boot() 命中缓存终态并直接进入 loadReader()
        await vi.waitFor(() => {
            expect(store.task()?.status).toBe("translating");
            expect(watchSpy).toHaveBeenCalledWith("t_rerun_404");
        });
        expect(store.readerGone()).toBe(false);
        expect(store.fatal()).toBe("");
        expect(store.manifest()).toBeNull();

        dispose();
    });

    it("boot() 命中稀疏列表行时延后 snapshot 至次级门控，回包携带更新终态 rev 时重载新 rev", async () => {
        const sparseRow = {
            task_id: "t_new_rev",
            kind: "arxiv" as const,
            status: "done" as const,
            progress: 100,
            message: "",
            counters: {},
            error: null,
            published_rev: 1,
            last_seq: 1,
            created_at: 1_700_000_000,
            updated_at: 1_700_000_000,
            arxiv_id: null,
            model: "",
            published_engine: null,
            source_name: "",
            stage: null,
            target_lang: "zh-CN" as const,
            title: "Sparse",
        };
        vi.spyOn(api, "tasks").mockResolvedValueOnce([sparseRow]);
        await taskStore.refresh();
        expect(taskStore.isRich("t_new_rev")).toBe(false);

        const readerSpy = vi.spyOn(api, "reader").mockResolvedValue({
            view: "pdf",
            alignment: { kind: "pages" },
            documents: {
                original: { url: "/en.pdf", version: "v1", pages: 1 },
            },
        });
        vi.spyOn(api, "files").mockResolvedValue({ artifacts: {} } as never);
        const snapSpy = vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_new_rev", {
                status: "done",
                published_rev: 2,
                last_seq: 9,
            }),
        );
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(settingsStore, "refresh").mockResolvedValue(undefined);
        vi.spyOn(globalThis, "fetch").mockResolvedValue(
            new Response(null, { status: 404 }),
        );

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_new_rev" });
        });

        await vi.waitFor(() => {
            expect(store.info()?.view).toBe("pdf");
        });
        // 首屏 PDF 落地前不发 snapshot
        expect(snapSpy).not.toHaveBeenCalled();

        store.setPdfSettled(true);
        await vi.waitFor(() => {
            expect(snapSpy).toHaveBeenCalledTimes(1);
            expect(readerSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
            expect(store.task()?.published_rev).toBe(2);
        });

        dispose();
    });

    it("reader 返回 dual_url 时立即拉取 dual.json，不请求 api.files 且不重复请求", async () => {
        const readerDef = deferred<ReaderInfo>();
        const dualDef = deferred<Response>();

        vi.spyOn(api, "reader").mockReturnValue(readerDef.promise);
        const filesSpy = vi
            .spyOn(api, "files")
            .mockResolvedValue({ artifacts: {} } as never);
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_race_reader", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        const fetchSpy = vi
            .spyOn(globalThis, "fetch")
            .mockReturnValue(dualDef.promise);

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_race_reader" });
        });

        const loadPromise = store.loadReader({
            preserveReading: false,
            revKey: "rev:1:done",
            skipSnapshot: true,
        });

        readerDef.resolve({
            view: "pdf",
            alignment: { kind: "pages" },
            documents: {},
            dual_url:
                "/api/files/t_race_reader/dual.json?version=sha-from-reader",
        });
        await vi.waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1));
        expect(String(fetchSpy.mock.calls[0][0])).toBe(
            "/api/files/t_race_reader/dual.json?version=sha-from-reader",
        );

        dualDef.resolve(
            new Response(
                JSON.stringify({
                    chunks: [{ seq: 0, en: "hi", zh: "嗨", status: "ok" }],
                }),
                { status: 200 },
            ),
        );
        await loadPromise;
        expect(fetchSpy).toHaveBeenCalledTimes(1);
        expect(filesSpy).not.toHaveBeenCalled();
        await vi.waitFor(() =>
            expect(store.dual()?.chunks?.[0]?.zh).toBe("嗨"),
        );

        dispose();
    });
});

describe("2. readerStore refsSig 防单段重译重拉 refsLookup", () => {
    it("单段重译替换 chunks 数组且引用集不变时，不清空 refMeta 也不重调 refsLookup", async () => {
        const bibChunk: DualChunk = {
            seq: 1,
            en: "[[BIB_0]] Vaswani et al. arXiv:1706.03762",
            zh: "[[BIB_0]] Vaswani 等",
            status: "ok",
            ph: { "[[BIB_0]]": "\\bibitem{vaswani17}" },
        };
        const bodyChunk: DualChunk = {
            seq: 0,
            en: "Hello world.",
            zh: "旧译文",
            status: "ok",
        };
        vi.spyOn(api, "snapshot").mockResolvedValue(
            snap("t_sig", { status: "done", published_rev: 1 }),
        );
        vi.spyOn(api, "files").mockResolvedValue({ artifacts: {} } as never);
        vi.spyOn(api, "reader").mockResolvedValue({
            view: "html",
            alignment: { kind: "pages" },
            documents: {},
        });
        vi.spyOn(api, "refsKept").mockResolvedValue({ kept: {} });
        vi.spyOn(settingsStore, "refresh").mockResolvedValue(undefined);
        const lookupSpy = vi.spyOn(api, "refsLookup").mockResolvedValue({
            meta: { vaswani17: { title: "Attention Is All You Need" } },
        });
        vi.spyOn(globalThis, "fetch").mockResolvedValue(
            new Response(JSON.stringify({ chunks: [bodyChunk, bibChunk] }), {
                status: 200,
            }),
        );

        let dispose!: () => void;
        let store!: ReturnType<typeof createReaderStore>;
        createRoot((d) => {
            dispose = d;
            store = createReaderStore({ taskId: () => "t_sig" });
        });
        await store.loadReader({
            preserveReading: false,
            revKey: "rev:1:done",
            skipSnapshot: true,
        });
        await vi.waitFor(() => {
            expect(lookupSpy).toHaveBeenCalledTimes(1);
            expect(store.citeMeta("vaswani17")?.title).toBe(
                "Attention Is All You Need",
            );
        });

        // 模拟单段重译完成：seq=0 更新为新译文
        vi.useFakeTimers();
        vi.spyOn(api, "retranslateChunk").mockResolvedValueOnce({
            task_id: "t_sig",
            seq: 0,
            status: "queued",
        });
        vi.spyOn(api, "taskChunksSeqs").mockResolvedValueOnce({
            total: 1,
            chunks: [
                {
                    chunk_id: "c0",
                    seq: 0,
                    kind: "paragraph",
                    en: "Hello world.",
                    zh: "新译文",
                    status: "ok",
                },
            ],
        });
        const p = store.retranslateChunk(0);
        await vi.advanceTimersByTimeAsync(1600);
        await p;

        expect(store.dual()?.chunks?.[0]?.zh).toBe("新译文");
        // 引用签名未变 → refMeta 保留，refsLookup 不重调
        expect(store.citeMeta("vaswani17")?.title).toBe(
            "Attention Is All You Need",
        );
        expect(lookupSpy).toHaveBeenCalledTimes(1);

        dispose();
    });
});

describe("3. HtmlPane WeakMap<DualChunk> 缓存", () => {
    it("500 段中仅替换 1 段对象引用时，只重解析该 1 段", () => {
        const chunks: DualChunk[] = Array.from({ length: 500 }, (_, i) => ({
            seq: i,
            en: i === 10 ? "See [[CITE_0]] for details." : `Paragraph ${i}.`,
            zh: `第 ${i} 段`,
            status: "ok",
            ph: i === 10 ? { "[[CITE_0]]": "\\cite{k1}" } : undefined,
        }));
        const calls: number[] = [];
        const spyParser = (c: DualChunk) => {
            calls.push(c.seq);
            return {
                bucket: c.src_file ?? "",
                citeNums: c.seq === 10 ? [0] : [],
                hasTokens: c.seq === 10,
                occs:
                    c.seq === 10
                        ? [
                              {
                                  seq: 10,
                                  charOff: 4,
                                  enLen: 26,
                                  keys: ["k1"],
                                  text: "See k1.",
                                  zhText: "见 k1。",
                                  chunk: c,
                              },
                          ]
                        : [],
                bibs: [],
            };
        };

        const map1 = buildCiteUsageMapCached(chunks, spyParser);
        expect(calls).toHaveLength(500);
        expect(map1.hasTokens).toBe(true);
        expect(map1.byKey.get("k1")?.length).toBe(1);

        calls.length = 0;
        // 单段重译：仅 seq=42 生成新对象，其余 499 段引用原样复用
        const nextChunks = chunks.map((c) =>
            c.seq === 42 ? { ...c, zh: "重译后的第 42 段" } : c,
        );
        const map2 = buildCiteUsageMapCached(nextChunks, spyParser);
        expect(calls).toEqual([42]);
        expect(map2.hasTokens).toBe(true);
        expect(map2.byKey.get("k1")?.length).toBe(1);
    });
});

describe("4. taskStore error.message 保护 / pollListWanted 单批归并 / taskByArxiv O(1)", () => {
    it("mergeTaskError / mergeRichTask / inheritRich 在同 seq 同 code 下保留更长的 error.message", async () => {
        const longMsg = "full compiler traceback ".repeat(30); // > 300 chars
        const shortMsg = longMsg.slice(0, 300);
        const rich = snap("t_err", {
            status: "fault",
            last_seq: 12,
            error: {
                code: "compile_failed",
                message: longMsg,
                retryable: true,
            },
        });
        const truncated = snap("t_err", {
            status: "fault",
            last_seq: 12,
            updated_at: 200,
            error: {
                code: "compile_failed",
                message: shortMsg,
                retryable: true,
            },
        });

        // mergeTaskError & mergeRichTask
        expect(mergeTaskError(truncated, rich, false)?.message).toBe(longMsg);
        expect(mergeRichTask(rich, truncated).error?.message).toBe(longMsg);

        // 重跑 / 新 seq / 不同 code / error=null → 允许更新
        expect(
            mergeTaskError(
                snap("t_err", { status: "queued", last_seq: 12, error: null }),
                rich,
                true,
            ),
        ).toBeNull();
        expect(
            mergeTaskError(
                snap("t_err", {
                    status: "fault",
                    last_seq: 13,
                    error: { code: "compile_failed", message: shortMsg },
                }),
                rich,
                false,
            )?.message,
        ).toBe(shortMsg);
        expect(
            mergeTaskError(
                snap("t_err", {
                    status: "fault",
                    last_seq: 12,
                    error: { code: "timeout", message: shortMsg },
                }),
                rich,
                false,
            )?.message,
        ).toBe(shortMsg);

        // taskStore.refresh 同样保护更长 error.message
        taskStore.upsert(rich);
        vi.spyOn(api, "tasks").mockResolvedValueOnce([truncated]);
        await taskStore.refresh();
        expect(taskStore.task("t_err")?.error?.message).toBe(longMsg);
    });

    it("pollListWanted 单批归并保留未变行引用、保留 pin 行并收敛完成任务", async () => {
        vi.useFakeTimers();
        const r1 = snap("pl_1", {
            status: "translating",
            last_seq: 5,
            updated_at: 100,
            progress: 50,
        });
        const r2 = snap("pl_2", {
            status: "translating",
            last_seq: 8,
            updated_at: 100,
            progress: 80,
        });
        vi.spyOn(api, "tasks").mockResolvedValueOnce([r1, r2]);
        await taskStore.refresh();
        const prevR1 = taskStore.task("pl_1");

        // 下一拍 pl_1 关键字段完全未变（新对象实例），pl_2 终态完成
        vi.spyOn(api, "tasks").mockResolvedValueOnce([
            { ...r1, counters: { ...r1.counters } },
            snap("pl_2", {
                status: "done",
                last_seq: 10,
                updated_at: 120,
                progress: 100,
            }),
        ]);
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);

        expect(taskStore.task("pl_1")).toBe(prevR1);
        expect(taskStore.task("pl_2")?.status).toBe("done");

        // 下一拍仅 title 与 stage 变化（同 last_seq/updated_at/status）→ 必须更新而非误判未变
        vi.spyOn(api, "tasks").mockResolvedValueOnce([
            { ...r1, title: "Updated Title", stage: "compiling" },
        ]);
        await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
        expect(taskStore.task("pl_1")?.title).toBe("Updated Title");
        expect(taskStore.task("pl_1")?.stage).toBe("compiling");

        taskStore.unwatch("pl_1");
        taskStore.unwatch("pl_2");
    });

    it("taskByArxiv 通过 memo Map 索引按优先级选行并随状态变化更新", () => {
        taskStore.upsert(
            snap("ax_fail", {
                status: "fault",
                arxiv_id: "2401.12345",
                updated_at: 300,
            }),
        );
        taskStore.upsert(
            snap("ax_act", {
                status: "translating",
                arxiv_id: "arXiv:2401.12345v2",
                updated_at: 200,
            }),
        );
        expect(taskStore.taskByArxiv("2401.12345")?.task_id).toBe("ax_act");

        taskStore.upsert(
            snap("ax_done", {
                status: "done",
                arxiv_id: "2401.12345",
                updated_at: 100,
            }),
        );
        expect(
            taskStore.taskByArxiv("https://arxiv.org/abs/2401.12345v1")
                ?.task_id,
        ).toBe("ax_done");
    });
});

describe("5. /api/health 并发去重（fetchHealthShared）", () => {
    it("并发调用只打一次 /api/health，失败结案后不永久缓存", async () => {
        const d1 = deferred<typeof localHealth>();
        const healthSpy = vi
            .spyOn(api, "health")
            .mockReturnValueOnce(d1.promise);
        vi.spyOn(api, "getSettings").mockResolvedValue({
            target_lang: "zh-CN",
        });
        vi.spyOn(api, "getChannels").mockResolvedValue({
            channels: [],
            route: { channel_id: "auto", model: "" },
            active_id: "",
            active_model: "",
            cooling: [],
        });

        const hh = createHomeHealth();
        const pSettings = settingsStore.refresh();
        hh.ensure();
        const pDirect = fetchHealthShared();

        expect(healthSpy).toHaveBeenCalledTimes(1);

        d1.reject(new Error("temporary outage"));
        await Promise.all([pSettings, pDirect]);
        expect(hh.health()).toBeNull();

        // 失败后重试应重新发起请求（未永久缓存失败）
        healthSpy.mockResolvedValueOnce(localHealth);
        const h2 = await fetchHealthShared();
        expect(healthSpy).toHaveBeenCalledTimes(2);
        expect(h2?.ok).toBe(true);
        hh.dispose();
    });
});
