/**
 * 共享 API 类型：直接基于 OpenAPI 生成物（./schema.gen + ./enums.gen）的薄别名，
 * 辅以客户端独有的错误类、BYOK 请求头、上传进度回调与状态守卫。
 */

import type { components } from "./schema.gen";
import {
    CHUNK_STATUSES,
    KIND_URL,
    REASONING_EFFORTS,
    STAGES,
    TARGET_LANGS,
    TASK_KINDS,
    TASK_STATUSES,
    TERMINAL_STATUSES,
} from "./enums.gen";

export * from "./enums.gen";

type S = components["schemas"];

export type TaskStatus = (typeof TASK_STATUSES)[number];
export type TaskStage = (typeof STAGES)[number];
export type TaskKind = (typeof TASK_KINDS)[number];
export type TargetLang = (typeof TARGET_LANGS)[number];
export type ChunkStatus = (typeof CHUNK_STATUSES)[number];
export type ReasoningEffort = "" | (typeof REASONING_EFFORTS)[number];

export type TaskCounters = S["TaskCounters"];
export type TaskError = S["TaskError"];
export type StageUsage = S["StageUsage"];
export type TaskUsage = S["TaskUsage"];
export type TaskOptions = S["TaskOptions"];
export type FrontMatterOptions = S["FrontMatterOptions"];
export type TaskSummary = S["TaskListItem"];
export type TaskDetail = S["TaskSnapshot"];
export type TaskCore = Pick<
    TaskSummary,
    | "task_id"
    | "kind"
    | "status"
    | "progress"
    | "message"
    | "created_at"
    | "updated_at"
    | "counters"
    | "published_rev"
    | "last_seq"
    | "readable"
    | "shareable"
    | "last_read_at"
    | "error"
    | "published_engine"
    | "stage"
    | "arxiv_id"
>;
export type TaskSnapshot = TaskDetail;
export type TaskListItem = TaskSummary;
export type TaskListResponse = S["TaskListResponse"];
export type TaskRow = TaskSummary | TaskDetail;

// ---------- 10-event SSE 帧 ----------
export type TaskEventFrame = S["TaskEventFrame"];
export type StageEvent = S["StageEventData"];
export type ChunkItem = S["ChunkEventItem"];
export type ChunkEvent = S["ChunkEventData"];
export type LogEvent = S["LogEventData"];
export type WarningEvent = S["WarningEventData"];
export type TaskErrorEvent = S["ErrorEventData"];
export type DoneStats = S["DoneStats"];
export type DoneEvent = S["DoneEventData"];
export type ResyncEvent = S["ResyncEventData"];
export type FixloopRound = S["FixloopRound"];
export type FixloopEvent = S["FixloopEventData"];
export type LogfixEvent = S["LogfixEventData"];

export type TranslateOptions = S["TranslateRequest"];
export type TranslateResponse = S["AcceptedResponse"];
export type ArxivVersionsResponse = S["ArxivVersionsResponse"];
export type SharePackResponse = S["SharePackResponse"];
export type SlimReport = S["SlimReport"];
export type LatexCutRequest = S["LatexCutRequest"];
export type LatexCutResponse = S["LatexCutResponse"];

export interface ByokHeaders {
    apiKey?: string;
    baseUrl?: string;
    model?: string;
    dialect?: string;
    idempotencyKey?: string;
}

export type FileKind = (typeof KIND_URL)[keyof typeof KIND_URL];
export const DB_TO_URL_KIND: Record<string, FileKind> = KIND_URL;
export type FileManifest = S["FileManifestResponse"];

// ---------- Reader & Dual ----------
export type Pos = S["Pos"];
export type RegionCoord = S["RegionCoord"];
export type AlignmentPair = S["AlignmentPair"];
export type AlignmentRegion = S["AlignmentRegion"];
export type Alignment = S["Alignment"];
export type ReadingState = S["ReadingState"];
export type ReaderInfo = S["ReaderInfoResponse"];
export type AlignResponse = S["AlignResponse"];
export type DualChunk = S["DualChunk"];
export type DualJson = S["DualJson"];
export type TaskChunkRow = S["TaskChunkRow"];
export type TaskChunksPage = S["TaskChunksPage"];
export type RetranslateChunkResponse = S["RetranslateChunkResponse"];

// ---------- Settings & Channels ----------
export type Settings = Partial<S["SettingsResponse"]> & S["SettingsPutRequest"];
export type ModelRuntime = S["ModelRuntime"];
export type ChannelRuntimeResponse = S["ChannelRuntimeResponse"];
export type ProbeModelReport = S["ModelProbeResult"];
export type ProbeReport = S["ProbeReport"];
export type ChannelModel = S["ModelEntry"];
export type Channel = S["PublicChannel"];
export type ChannelRoute = S["RouteConfig"];
export type ChannelWrite = S["ChannelInput"];
export type ChannelsView = S["ChannelsViewResponse"];
export type ChannelPreset = S["ChannelPresetItem"];
export type ChannelProbeReq =
    S["ChannelProbeByIdRequest"] | S["ChannelProbeBareRequest"];

// ---------- Health & Tools ----------
export type EnvOverrideStatus = S["EnvOverrideStatus"];
export type ReadinessStatus = S["ReadinessStatus"];
export type InstallToolResponse = S["InstallToolResponse"];
export type Health = S["LocalHealthResponse"] | S["ServerHealthResponse"];

// ---------- Discover & Refs ----------
export type DiscoverPaper = S["DiscoverPaper"];
export type DiscoverFeed = S["DiscoverFeedResponse"];
export type DiscoverHit = S["DiscoverHit"];
export type AxOverview = S["DiscoverOverviewResponse"];
export type BibDoc = S["BibDoc"];
export type BibEntry = S["BibEntry"];
export type BibSource = S["BibDoc"]["source"];
export type RefMeta = S["RefMeta"];
export type RefsMetaResponse = S["RefsMetaResponse"];
export type KeptRefsResponse = S["KeptRefsResponse"];
export type KeptRefPutRequest = S["KeptRefPutRequest"];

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
