// REST 面 —— §2 JSON/上传端点。错误一律 {detail, code?} → ApiError。
// client.ts 门面对外再导出。

import { createFp, fileFp, intentKey, intentSettle } from "./idem";
import {
    ApiError,
    type AxOverview,
    type ByokHeaders,
    type ChannelPreset,
    type ChannelProbeReq,
    type ChannelRoute,
    type ChannelRuntimeResponse,
    type ChannelsView,
    type ChannelWrite,
    type DiscoverCategory,
    type DiscoverFeed,
    type DiscoverHit,
    type FileKind,
    type FileManifest,
    type Health,
    type LibraryAction,
    type LibraryResponse,
    type KeptRef,
    type KeptRefsResponse,
    type LatexCutRequest,
    type LatexCutResponse,
    type ProbeReport,
    type ReaderInfo,
    type ReadingState,
    type RefLookupItem,
    type RefsLookupResponse,
    type RetranslateChunkResponse,
    type Settings,
    type SharePackResponse,
    type SlimReport,
    type TaskChunksPage,
    type TaskListResponse,
    type TaskRow,
    type TaskSnapshot,
    type TranslateOptions,
    type TranslateResponse,
    type UploadProgress,
} from "./types";

const BASE = "/api";

/** 默认请求超时（15s）；request() 支持通过 init.signal 覆盖（上传请求单独走 UPLOAD_TIMEOUT_MS）。 */
export const REQUEST_TIMEOUT_MS = 15_000;

/** /reader 首开的宽限——seqpos 缓存未命中时服务端懒算要重解析整本
 *  pypdf CMap（实测大稿 ~19s），默认 15s 必然 abort 成 "signal timed out"。 */
const READER_TIMEOUT_MS = 60_000;

/** 上传 xhr 超时——10min：80MB 上限在 ~150KB/s 慢链约 9min 传完 */
const UPLOAD_TIMEOUT_MS = 10 * 60_000;

/**
 * 错误体 → ApiError——request/xhrRequest 同一契约（{detail,code?,task_id?}，
 * 非对象体全缺席）。statusText 形参即 detail 兜底值，调用方各自定（fetch 直用，
 * xhr 空串时降 HTTP 状态码）。
 */
function toApiError(
    status: number,
    statusText: string,
    body: unknown,
): ApiError {
    let detail = statusText;
    let code: string | undefined;
    let taskId: string | undefined;
    if (body && typeof body === "object") {
        const b = body as Record<string, unknown>;
        if (typeof b.detail === "string") detail = b.detail;
        if (typeof b.code === "string") code = b.code;
        if (typeof b.task_id === "string") taskId = b.task_id;
    }
    return new ApiError(status, detail, code, taskId);
}

async function fetchResponse(
    path: string,
    init?: RequestInit,
): Promise<Response> {
    const res = await fetch(`${BASE}${path}`, {
        ...init,
        signal:
            init?.signal ?? AbortSignal.timeout?.(REQUEST_TIMEOUT_MS) ?? null,
    });
    if (!res.ok) {
        let body: unknown;
        try {
            body = await res.json();
        } catch {
            /* 非 JSON 错误体 */
        }
        throw toApiError(res.status, res.statusText, body);
    }
    return res;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
    const res = await fetchResponse(path, init);
    if (res.status === 204) return undefined as T;
    const ct = res.headers.get("content-type") ?? "";
    return (ct.includes("json") ? res.json() : res.text()) as Promise<T>;
}

const RETRANSLATE_CURSOR = "X-Texlate-Retranslate-Cursor";

async function requestRetranslation<T>(path: string, init: RequestInit) {
    const res = await fetchResponse(path, init);
    const body: T = await res.json();
    const cursor = res.headers.get(RETRANSLATE_CURSOR);
    return { ...body, ...(cursor ? { cursor } : {}) };
}

/**
 * XHR 版 request——fetch 无上传进度事件，带 onProgress 的 multipart
 * 提交走此路。响应解析口径与 request 一致（JSON 错误体 → ApiError，
 * 网络层失败/超时 → TypeError：createRequest 按「未决」留 idem key）。
 */
function xhrRequest<T>(
    path: string,
    init: RequestInit,
    onProgress?: UploadProgress,
): Promise<T> {
    return new Promise<T>((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open(init.method ?? "POST", `${BASE}${path}`);
        const headers = (init.headers ?? {}) as Record<string, string>;
        for (const [k, v] of Object.entries(headers))
            xhr.setRequestHeader(k, v);
        if (onProgress) {
            xhr.upload.onprogress = (e: ProgressEvent) => {
                if (e.lengthComputable && e.total > 0)
                    onProgress(e.loaded, e.total);
            };
        }
        const sig = init.signal;
        const onAbort = () => xhr.abort();
        const cleanupAbort = () => {
            sig?.removeEventListener("abort", onAbort);
        };
        xhr.onload = () => {
            cleanupAbort();
            const ct = xhr.getResponseHeader("content-type") ?? "";
            let body: unknown = xhr.responseText;
            if (ct.includes("json") && xhr.responseText) {
                try {
                    body = JSON.parse(xhr.responseText);
                } catch {
                    /* 非 JSON 体按原文 */
                }
            }
            if (xhr.status >= 200 && xhr.status < 300) {
                resolve((xhr.status === 204 ? undefined : body) as T);
                return;
            }
            reject(
                toApiError(
                    xhr.status,
                    xhr.statusText || `HTTP ${xhr.status}`,
                    body,
                ),
            );
        };
        xhr.onerror = () => {
            cleanupAbort();
            reject(new TypeError("failed to fetch"));
        };
        xhr.onabort = () => {
            cleanupAbort();
            reject(new TypeError("upload aborted"));
        };
        // 上传裸挂（连接滞留）此前无超时——用户只能干等。TypeError 与
        // onerror 同类：createRequest 按「未决」留 idem key，重试复用不双建
        xhr.timeout = UPLOAD_TIMEOUT_MS;
        xhr.ontimeout = () => {
            cleanupAbort();
            reject(new TypeError("upload timeout"));
        };
        // init.signal 接 abort——上传路此前丢 signal，取消语义传不进 XHR
        if (sig) {
            if (sig.aborted) {
                reject(new TypeError("upload aborted"));
                return;
            }
            sig.addEventListener("abort", onAbort, { once: true });
        }
        xhr.send((init.body as XMLHttpRequestBodyInit | null) ?? null);
    });
}

function byokHeaders(byok?: ByokHeaders): Record<string, string> {
    const h: Record<string, string> = {};
    if (byok?.apiKey) h["X-Texlate-Key"] = byok.apiKey;
    if (byok?.baseUrl) h["X-Texlate-Base-URL"] = byok.baseUrl;
    if (byok?.model) h["X-Texlate-Model"] = byok.model;
    if (byok?.dialect) h["X-Texlate-Dialect"] = byok.dialect;
    if (byok?.idempotencyKey) h["Idempotency-Key"] = byok.idempotencyKey;
    return h;
}

/**
 * create 三路（translate/upload/shareImport）共用：生成/复用/结案 Idempotency-Key。
 * onProgress 仅在 multipart 上传路传入（fetch 无上传进度 → xhrRequest）；
 * JSON 路恒走 fetch。
 */
async function createRequest<T>(
    fp: string,
    path: string,
    init: RequestInit,
    onProgress?: UploadProgress,
): Promise<T> {
    const headers = { ...(init.headers as Record<string, string> | undefined) };
    const send = (i: RequestInit) =>
        onProgress ? xhrRequest<T>(path, i, onProgress) : request<T>(path, i);
    if (headers["Idempotency-Key"]) return send(init);
    const key = intentKey(fp);
    headers["Idempotency-Key"] = key;
    try {
        const res = await send({ ...init, headers });
        intentSettle(fp, key);
        return res;
    } catch (e) {
        // ApiError = 服务端已回话 → 结案；TypeError/AbortError = 未决 → 留 key 待重发
        if (e instanceof ApiError) intentSettle(fp, key);
        throw e;
    }
}

export const api = {
    library: () => request<LibraryResponse>("/library"),
    editLibrary: (action: LibraryAction) =>
        request<LibraryResponse>("/library", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(action),
            signal:
                action.action === "enrich"
                    ? AbortSignal.timeout?.(300_000)
                    : undefined,
        }),
    health: () => request<Health>("/health"),
    /**
     * 任务列表全量拉取——服务端 ``limit`` 默认 100（上限 1000），裸调
     * 会静默截断长列表；按 ``{tasks,total}`` 信封 offset 翻页收全。
     */
    tasks: async (status?: string): Promise<TaskRow[]> => {
        const PAGE = 1000;
        // 防御页数上限：无 total 且对端无视 offset（恒回满页）时防无限翻页
        const MAX_PAGES = 100;
        const out: TaskRow[] = [];
        for (let i = 0; i < MAX_PAGES; i++) {
            const q = new URLSearchParams({
                limit: String(PAGE),
                offset: String(out.length),
            });
            if (status) q.set("status", status);
            const res = await request<TaskListResponse>(`/tasks?${q}`);
            const page = res.tasks ?? [];
            out.push(...page);
            // 代理或旧端点可能缩小每页上限。只在没有 total 时用短页判尾。
            if (
                res.total != null ? out.length >= res.total : page.length < PAGE
            )
                return out;
            if (!page.length) break;
        }
        // 缺页时保留 store 的上次完整列表，避免把未收到的任务当作已删除。
        throw new Error("Incomplete task list");
    },

    translate(arxivId: string, body?: TranslateOptions, byok?: ByokHeaders) {
        return createRequest<TranslateResponse>(
            createFp("translate", { arxivId, body: body ?? null }, byok),
            `/arxiv/${encodeURIComponent(arxivId)}/translate`,
            {
                method: "POST",
                headers: {
                    "content-type": "application/json",
                    ...byokHeaders(byok),
                },
                body: JSON.stringify(body ?? {}),
            },
        );
    },

    upload(
        file: File,
        fields?: {
            target_lang?: string;
            model?: string;
            main?: string;
            options?: object;
        },
        byok?: ByokHeaders,
        onProgress?: UploadProgress,
    ) {
        const fd = new FormData();
        fd.append("file", file);
        if (fields?.target_lang) fd.append("target_lang", fields.target_lang);
        if (fields?.model) fd.append("model", fields.model);
        if (fields?.main) fd.append("main", fields.main);
        if (fields?.options)
            fd.append("options", JSON.stringify(fields.options));
        return createRequest<TranslateResponse>(
            createFp(
                "upload",
                { file: fileFp(file), fields: fields ?? null },
                byok,
            ),
            "/upload",
            { method: "POST", headers: byokHeaders(byok), body: fd },
            onProgress,
        );
    },

    /** .share.zip 共享包导入（model/lang/arxiv_id 由包内 manifest 自描述） */
    shareImport(
        file: File,
        options?: object,
        byok?: ByokHeaders,
        onProgress?: UploadProgress,
    ) {
        const fd = new FormData();
        fd.append("file", file);
        if (options) fd.append("options", JSON.stringify(options));
        return createRequest<TranslateResponse>(
            createFp(
                "shareImport",
                { file: fileFp(file), options: options ?? null },
                byok,
            ),
            "/share/import",
            { method: "POST", headers: byokHeaders(byok), body: fd },
            onProgress,
        );
    },

    /** 终态任务事后打 .share.zip 入共享目录（§6；幂等——已打过直返同 share_key） */
    sharePack: (taskId: string) =>
        request<SharePackResponse>(
            `/task/${encodeURIComponent(taskId)}/share/pack`,
            {
                method: "POST",
            },
        ),

    snapshot: (taskId: string) =>
        request<TaskSnapshot>(`/task/${encodeURIComponent(taskId)}`),
    /** 单段重译只查询指定序号，seq 与分页偏移无关。 */
    taskChunksSeqs(taskId: string, seqs: number[], cursor?: string) {
        const q = new URLSearchParams({ seqs: seqs.join(",") });
        return requestRetranslation<TaskChunksPage>(
            `/task/${encodeURIComponent(taskId)}/chunks?${q}`,
            { headers: cursor ? { [RETRANSLATE_CURSOR]: cursor } : {} },
        );
    },
    cancel: (taskId: string) =>
        request(`/task/${encodeURIComponent(taskId)}/cancel`, {
            method: "POST",
        }),
    deleteTask: (taskId: string) =>
        request<void>(`/task/${encodeURIComponent(taskId)}`, {
            method: "DELETE",
        }),
    /** 批量瘦身：终态任务 workdir 清未登记字节——产物/记录全留，非破坏；
     *  dry=true 只算不删，给清理 UI 出「约可释放 X」预估 */
    slimTasks: (opts?: { dry?: boolean }) =>
        request<SlimReport>(`/tasks/slim${opts?.dry ? "?dry=1" : ""}`, {
            method: "POST",
        }),
    // needs_auth 任务重试必须重带 X-Texlate-Key（BYOK 经 headers 透传）
    retry: (
        taskId: string,
        body?: { main?: string; options?: object },
        byok?: ByokHeaders,
    ) =>
        request<TranslateResponse>(
            `/task/${encodeURIComponent(taskId)}/retry`,
            {
                method: "POST",
                headers: {
                    "content-type": "application/json",
                    ...byokHeaders(byok),
                },
                body: JSON.stringify(body ?? {}),
            },
        ),
    /** 单段重译（M8 用户侧入口）——202 入队 worker 重译 job，完成后前端轮询 chunks 刷新 */
    retranslateChunk(
        taskId: string,
        seq: number,
        byok?: ByokHeaders,
        target?: { chunkId?: string; dualVersion?: string },
    ) {
        const q = new URLSearchParams();
        if (target?.chunkId) q.set("chunk_id", target.chunkId);
        if (target?.dualVersion) q.set("dual_version", target.dualVersion);
        return requestRetranslation<RetranslateChunkResponse>(
            `/task/${encodeURIComponent(taskId)}/chunk/${seq}/retranslate${q.size ? `?${q}` : ""}`,
            { method: "POST", headers: byokHeaders(byok) },
        );
    },

    /** POST /api/task/{id}/latex —— 切取选中段/句的 LaTeX 源码 */
    taskLatex: (taskId: string, body: LatexCutRequest) =>
        request<LatexCutResponse>(`/task/${encodeURIComponent(taskId)}/latex`, {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify(body),
        }),

    files: (taskId: string) =>
        request<FileManifest>(`/files/${encodeURIComponent(taskId)}`),
    fileUrl(
        taskId: string,
        kind: FileKind,
        opts?: { download?: boolean; version?: string },
    ) {
        const q = new URLSearchParams();
        if (opts?.download) q.set("download", "1");
        if (opts?.version) q.set("version", opts.version);
        const qs = q.toString();
        return `${BASE}/files/${encodeURIComponent(taskId)}/${kind}${qs ? `?${qs}` : ""}`;
    },

    reader: (taskId: string) =>
        request<ReaderInfo>(`/task/${encodeURIComponent(taskId)}/reader`, {
            signal: AbortSignal.timeout?.(READER_TIMEOUT_MS) ?? null,
        }),
    /**
     * keepalive=true 走 fetch keepalive——pagehide 冲刷期请求可在页面
     * 卸载后送达（载荷上限 64KB，阅读态远低）。M5 关 tab 兜底。
     */
    putPosition(
        taskId: string,
        keep: ReadingState,
        opts?: { keepalive?: boolean },
    ) {
        return request<void>(
            `/task/${encodeURIComponent(taskId)}/reader/position`,
            {
                method: "PUT",
                headers: { "content-type": "application/json" },
                body: JSON.stringify(keep),
                keepalive: opts?.keepalive,
            },
        );
    },

    // ---------- discover：alphaXiv 代理面（上游挂 → 502，调用方整块隐藏） ----------
    discoverTopics: () => request<DiscoverCategory[]>("/discover/topics"),
    discoverFeed(opts?: {
        topics?: string[];
        sort?: string;
        interval?: string;
        page?: number;
        pageSize?: number;
    }) {
        const q = new URLSearchParams();
        q.set("compact", "true");
        for (const topic of opts?.topics ?? []) q.append("topic", topic);
        if (opts?.sort) q.set("sort", opts.sort);
        if (opts?.interval) q.set("interval", opts.interval);
        if (opts?.page != null) q.set("page", String(opts.page));
        if (opts?.pageSize != null) q.set("page_size", String(opts.pageSize));
        const qs = q.toString();
        return request<DiscoverFeed>(`/discover/feed${qs ? `?${qs}` : ""}`);
    },
    discoverSearch: (q: string) =>
        request<DiscoverHit[]>(`/discover/search?q=${encodeURIComponent(q)}`),
    discoverOverview: (arxivId: string) =>
        request<AxOverview>(
            `/discover/overview/${encodeURIComponent(arxivId)}`,
        ),
    /** OG 卡 PNG 直链（img src 用，不经 request——二进制非 JSON） */
    discoverOgUrl: (arxivId: string) =>
        `${BASE}/discover/og/${encodeURIComponent(arxivId)}`,

    // ---------- refs：引用悬浮卡远端增强（机会型；失败静默降级） ----------
    refsLookup: (refs: RefLookupItem[]) =>
        request<RefsLookupResponse>("/refs/lookup", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ refs }),
        }),

    // ---------- kept refs：文献收藏（M4 Phase B；refs.bib 的 keys 子集源） ----------
    /** 任务 kept 全集 {key: payload}——reader mount 时一次取回 */
    refsKept: (taskId: string) =>
        request<KeptRefsResponse>(
            `/task/${encodeURIComponent(taskId)}/refs/kept`,
        ),
    /** kept 写：写走 PUT /task/{id}/refs/kept，删走 DELETE /task/{id}/refs/kept/{key} */
    refsKeepWrite(
        taskId: string,
        key: string,
        payload: KeptRef | null,
    ): Promise<void> {
        if (payload === null) {
            return request<void>(
                `/task/${encodeURIComponent(taskId)}/refs/kept/${encodeURIComponent(key)}`,
                { method: "DELETE" },
            );
        }
        return request<void>(`/task/${encodeURIComponent(taskId)}/refs/kept`, {
            method: "PUT",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ key, payload }),
        });
    },
    /**
     * refs.bib 导出直链——keys 缺省=kept 全集（无 kept 则全可解 key），
     * all=1 恒全量；download=1 让服务端落 Content-Disposition。
     */
    refsBibUrl(
        taskId: string,
        opts?: { keys?: string[]; all?: boolean; download?: boolean },
    ): string {
        const q = new URLSearchParams();
        if (opts?.keys?.length) q.set("keys", opts.keys.join(","));
        if (opts?.all) q.set("all", "1");
        if (opts?.download) q.set("download", "1");
        const qs = q.toString();
        return `${BASE}/task/${encodeURIComponent(taskId)}/refs.bib${qs ? `?${qs}` : ""}`;
    },

    getSettings: () => request<Settings>("/settings"),
    putSettings: (s: Settings) =>
        request<Settings>("/settings", {
            method: "PUT",
            headers: { "content-type": "application/json" },
            body: JSON.stringify(s),
        }),

    // ---------- channels：BYOK 渠道（server 形态整面 403——调用方按闸隐藏） ----------
    getChannels: () => request<ChannelsView>("/channels"),
    /** 整表替换写——卡面任一改动（启用/删除/新建/编辑/排序）都折成全量 PUT；
     *  route 缺省承旧值，显式传即一并写 */
    putChannels: (channels: ChannelWrite[], route?: ChannelRoute) =>
        request<ChannelsView>("/channels", {
            method: "PUT",
            headers: { "content-type": "application/json" },
            body: JSON.stringify(route ? { channels, route } : { channels }),
        }),
    /** 路由选择写——渠道表本体不动，只改 route 小节 */
    setChannelRoute: (route: ChannelRoute) =>
        request<ChannelsView>("/channels/route", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify(route),
        }),
    /** 服务商预设目录——新建渠道表单预填面 */
    getChannelPresets: () =>
        request<{ presets: ChannelPreset[] }>("/channels/presets"),
    /** 两段探针：{id} 走渠道凭据阶梯；裸 {base_url,api_key,…} 必须自带 key（exfil 闸） */
    channelRuntime: () => request<ChannelRuntimeResponse>("/channels/runtime"),
    probeChannel: (req: ChannelProbeReq) =>
        request<ProbeReport>("/channels/probe", {
            // 8 秒目录请求，加上最多两轮并发短测（每轮 25 秒）。
            signal: AbortSignal.timeout(65_000),
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify(req),
        }),
};

/** URL 安全拼接 download=1，兼容已带 ?rev=... 等查询串与 #hash */
export function appendDownloadParam(url: string): string {
    const hashIdx = url.indexOf("#");
    const base = hashIdx >= 0 ? url.slice(0, hashIdx) : url;
    const hash = hashIdx >= 0 ? url.slice(hashIdx) : "";
    const qIdx = base.indexOf("?");
    const path = qIdx >= 0 ? base.slice(0, qIdx) : base;
    const params = new URLSearchParams(qIdx >= 0 ? base.slice(qIdx + 1) : "");
    params.set("download", "1");
    return `${path}?${params.toString()}${hash}`;
}
