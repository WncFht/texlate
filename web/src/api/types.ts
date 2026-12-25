// 共享类型 —— 基于 OpenAPI 生成物 (./schema.gen + ./enums.gen) 的薄别名，
// 加客户端独有辅助（ApiError / ByokHeaders / UploadProgress / 状态与形态守卫）。
// client.ts 门面对外再导出；本文件不含运行时请求逻辑。

import type { components } from "./schema.gen";
import {
    ENGINE_NAMES,
    ERROR_CODES,
    KIND_URL,
    PROBE_VERDICTS,
    REASONING_EFFORTS,
    STAGES,
    TARGET_LANGS,
    TASK_KINDS,
    TASK_STATUSES,
    TERMINAL_STATUSES,
} from "./enums.gen";

export * from "./enums.gen";

type S = components["schemas"];

/** 保留索引签名类型的已知键 Omit（标准 Omit 在 [k: string]: unknown 上会坍缩所有具名键） */
type OmitKnown<T, K extends PropertyKey> = {
    [P in keyof T as string extends P
        ? P
        : P extends K
          ? never
          : P]: T[P];
};

/** Pydantic Optional[T]=None 在 OpenAPI 产出 T | null；FastAPI response_model_exclude_none 下省略 */
type StripNull<T> = unknown extends T ? T : Exclude<T, null>;
type DeepNoNull<T> = unknown extends T
    ? T
    : T extends readonly (infer U)[]
      ? DeepNoNull<U>[]
      : T extends Record<string, unknown>
        ? { [K in keyof T]: DeepNoNull<StripNull<T[K]>> }
        : StripNull<T>;

export type TaskStatus = (typeof TASK_STATUSES)[number];
export type TaskStage = (typeof STAGES)[number];
export type TaskKind = (typeof TASK_KINDS)[number] | string;
export type ErrorCode = (typeof ERROR_CODES)[number] | string;
export type EngineName = (typeof ENGINE_NAMES)[number];
export type TargetLang = (typeof TARGET_LANGS)[number];
export type ReasoningEffort = "" | (typeof REASONING_EFFORTS)[number];

export type TaskCounters = S["TaskCounters"];
export type TaskError = DeepNoNull<S["TaskError"]>;
export type TaskUsage = S["TaskUsage"];
export type TaskListItem = S["TaskListItem"];

export type TaskSnapshot = Omit<
    DeepNoNull<S["TaskSnapshot"]>,
    "kind" | "message" | "counters" | "stage" | "arxiv_id" | "error"
> & {
    kind: TaskKind;
    message?: string;
    counters?: TaskCounters;
    stage?: TaskStage | null;
    arxiv_id?: string | null;
    error?: TaskError | null;
    source_name?: string;
};

// ---------- 10-event SSE 帧（与 schema.gen.ts TaskEventFrame 严格对齐） ----------
export type TaskEventFrame = S["TaskEventFrame"];
export type StageEvent = S["StageEventData"];
export type ChunkStatus = S["ChunkEventItem"]["status"] | string;
export type ChunkItem = Omit<DeepNoNull<S["ChunkEventItem"]>, "status"> & {
    status: ChunkStatus;
};
export type ChunkEvent = Omit<S["ChunkEventData"], "items"> & {
    items: ChunkItem[];
};
export type LogEvent = S["LogEventData"];
export type WarningEvent = S["WarningEventData"];
export type TaskErrorEvent = S["ErrorEventData"];
export type DoneStats = S["DoneStats"];
export type DoneEvent = S["DoneEventData"];
export type ResyncEvent = S["ResyncEventData"];
export type FixloopRound = DeepNoNull<S["FixloopRound"]>;
export type FixloopCell = DeepNoNull<S["FixloopCell"]>;
export type FixloopEvent = DeepNoNull<S["FixloopEventData"]> & {
    rounds?: FixloopRound[];
    verdict?: string;
    floor_restored?: boolean;
};
export type LogfixEvent = DeepNoNull<S["LogfixEventData"]>;

export interface TranslateOptions {
    model?: string;
    target_lang?: string;
    glossary?: string;
    options?: {
        context_guidance?: boolean;
        concurrency?: number;
        engine?: string;
        prefer?: "reuse" | "fresh";
        source?: "eprint" | "html";
        share_pack?: boolean;
        front_matter?: {
            abstract?: boolean;
            title?: boolean;
            author?: boolean;
        };
        [key: string]: unknown;
    };
}

export interface ByokHeaders {
    apiKey?: string;
    baseUrl?: string;
    model?: string;
    dialect?: string;
    idempotencyKey?: string;
}

export type TranslateResponse = DeepNoNull<S["AcceptedResponse"]>;
export type SharePackResponse = S["SharePackResponse"];
export type SlimReport = S["SlimReport"];
export type LatexCutRequest = S["LatexCutRequest"];
export type LatexCutResponse = S["LatexCutResponse"];

export type FileKind = (typeof KIND_URL)[keyof typeof KIND_URL];
export const DB_TO_URL_KIND: Record<string, FileKind> = KIND_URL;
export type FileEntry = S["FileEntry"];
export type FileManifest = S["FileManifestResponse"];

// ---------- Reader & Dual ----------
export type Pos = DeepNoNull<S["Pos"]>;
export type RegionCoord = S["RegionCoord"];
export type AlignmentPair = DeepNoNull<S["AlignmentPair"]>;
export type AlignmentRegion = DeepNoNull<S["AlignmentRegion"]>;
export type Alignment = DeepNoNull<S["Alignment"]>;
export type ReaderDoc = S["ReaderDoc"];
export type ReaderViewKind = S["ReaderInfoResponse"]["view"];
export type ReadingState = DeepNoNull<S["ReadingState"]>;
export type ReaderKeep = ReadingState;
export type ReaderInfo = Omit<
    DeepNoNull<S["ReaderInfoResponse"]>,
    "view" | "alignment" | "reading"
> & {
    view?: ReaderViewKind;
    alignment?: Alignment;
    reading?: ReadingState | null;
};
export type DualChunk = DeepNoNull<S["DualChunk"]>;
export type DualJson = DeepNoNull<S["DualJson"]>;
export type TaskChunkRow = Omit<S["TaskChunkRow"], "status" | "chunk_id"> & {
    chunk_id?: string;
    status: ChunkStatus;
    ph?: Record<string, string>;
};
export type TaskChunksPage = Omit<S["TaskChunksPage"], "chunks"> & {
    chunks: TaskChunkRow[];
};

// ---------- Settings & Channels ----------
export type Settings = Partial<DeepNoNull<S["SettingsResponse"]>> &
    S["SettingsPutRequest"];
export type ProbeVerdict = (typeof PROBE_VERDICTS)[number] | string;
export type ProbeModelReport = S["ModelProbeResult"];
export type ProbeReport = Omit<S["ProbeReport"], "stage1"> & {
    stage1?: { verdict: ProbeVerdict; models?: string[]; detail?: string };
};
export type ChannelModel = Omit<
    S["ModelEntry"],
    "redirect_model" | "enabled" | "max_concurrency" | "reasoning_effort"
> & {
    redirect_model: string;
    enabled: boolean;
    max_concurrency: number | null;
    reasoning_effort?: ReasoningEffort;
};
export type Channel = Omit<
    S["PublicChannel"],
    "models" | "max_concurrency" | "last_probe"
> & {
    models: ChannelModel[];
    max_concurrency: number | null;
    last_probe?: ProbeReport | null;
};
export type ChannelRoute = Required<S["RouteConfig"]>;
export type ChannelWrite = Omit<S["ChannelInput"], "models"> & {
    models?: ChannelModel[];
};
export type ChannelsView = Omit<
    S["ChannelsViewResponse"],
    "channels" | "route"
> & {
    channels: Channel[];
    route: ChannelRoute;
};
export type ChannelPreset = S["ChannelPresetItem"];
export type ChannelProbeReq =
    | S["ChannelProbeByIdRequest"]
    | (Omit<S["ChannelProbeBareRequest"], "models"> & {
          models?: ChannelModel[];
      });

// ---------- Health（local vs server 形态判别） ----------
export type LocalHealthResponse = S["LocalHealthResponse"];
export type ServerHealthResponse = S["ServerHealthResponse"];
export type Health = LocalHealthResponse | ServerHealthResponse;

export function isLocalHealth(
    h: Health | null | undefined,
): h is LocalHealthResponse {
    return h != null && "compilers" in h && h.compilers != null;
}

// ---------- Discover & Refs ----------
export type DiscoverPaper = OmitKnown<
    DeepNoNull<S["DiscoverPaper"]>,
    "paper_summary" | "metrics"
> & {
    paper_summary?: { summary?: string; feedDescription?: string } & Record<
        string,
        unknown
    >;
    metrics?: {
        visits_count?: { all?: number; last_7_days?: number };
        total_votes?: number;
        public_total_votes?: number;
    } & Record<string, unknown>;
};
export type DiscoverFeed = OmitKnown<
    DeepNoNull<S["DiscoverFeedResponse"]>,
    "papers"
> & {
    papers?: DiscoverPaper[];
};
export type DiscoverHit = DeepNoNull<S["DiscoverHit"]>;
export type AxSummary = OmitKnown<
    DeepNoNull<S["AxSummary"]>,
    "feedDescription"
> & {
    feedDescription?: string | null;
};
export type AxCitation = DeepNoNull<S["AxCitation"]>;
export type AxOverview = Omit<
    S["DiscoverOverviewResponse"],
    "overview" | "summary" | "citations" | "lang" | "arxiv_id" | "alphaxiv_url"
> & {
    lang?: string;
    arxiv_id?: string;
    alphaxiv_url?: string;
    summary?: AxSummary | null;
    overview?: string | null;
    citations?: AxCitation[] | null;
};
export type RefLookupItem = DeepNoNull<S["RefLookupItem"]>;
export type RefMeta = DeepNoNull<S["RefMeta"]>;
export type RefsLookupResponse = {
    meta: Record<string, RefMeta>;
    degraded?: boolean;
};
export type KeptRef = DeepNoNull<S["KeptRef"]>;
export type KeptRefsResponse = {
    kept: Record<string, KeptRef>;
};

// ---------- 客户端错误与状态守卫 ----------
export class ApiError extends Error {
    constructor(
        public status: number,
        public detail: string,
        public code?: string,
        public taskId?: string,
    ) {
        super(detail);
        this.name = "ApiError";
    }
}

export const errText = (e: unknown): string =>
    e instanceof Error ? e.message : String(e);

export const apiErrText = (e: unknown): string =>
    e instanceof ApiError ? e.detail : errText(e);

export type UploadProgress = (loaded: number, total: number) => void;

const TERMINAL: ReadonlySet<TaskStatus> = new Set(TERMINAL_STATUSES);

export function isTerminal(status: TaskStatus): boolean {
    return TERMINAL.has(status);
}

export function isFailed(status: TaskStatus): boolean {
    return isTerminal(status) && status !== "done";
}
