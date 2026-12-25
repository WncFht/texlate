// API client —— 对齐 docs/spec/server.md 与 OpenAPI 生成物。
// 拆分门面：types=类型面 / rest=REST 端点 / sse=事件流 / idem=幂等键。
// 导入侧一律走本文件（ESLint no-restricted-imports 强制单入口）。

export * from "./types";
export {
    api,
    appendDownloadParam,
    landingHash,
    REQUEST_TIMEOUT_MS,
} from "./rest";
export {
    forgetTaskEvents,
    liveSeqWatermark,
    openTaskEvents,
    type CloseReason,
    type TaskChannel,
    type TaskEventHandlers,
    type TransportState,
} from "./sse";
