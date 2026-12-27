// channels/model —— 渠道管理共享常量、草稿类型与纯变换函数。

import type {
    Channel,
    ChannelModel,
    ChannelRoute,
    ChannelWrite,
    ProbeReport,
} from "../api/client";
import { fmt, t } from "../i18n";

export const MAX_MODELS = 8;
/** 卡片 chips 直显上限——超出折叠 +N */
export const CHIP_MAX = 4;
/** 相邻渠道 priority 间距——写径按展示序重发稀疏序号（对齐服务端 PRIORITY_STEP） */
export const PRIORITY_STEP = 10;
/** 渠道/模型并发上限域（与服务端 MAX_CONCURRENCY_CAP 同值） */
export const MAX_CONC = 64;

export interface Draft {
    id: string;
    name: string;
    preset: string;
    base_url: string;
    protocol: string;
    models: ChannelModel[];
    enabled: boolean;
    priority: number;
    max_concurrency: number | null;
    cred: "key" | "env";
    api_key: string;
    key_env: string;
    clear_credentials: boolean;
}

export type DrawerSec = "basic" | "cred" | "models";

export type FetchState =
    | { kind: "loading" }
    | { kind: "error"; text: string }
    | { kind: "list"; models: string[]; checked: Set<string> };

export interface TestRow {
    sample?: string;
    name: string;
    verdict: string;
    latency_s?: number;
    detail?: string;
    listed?: boolean | null;
}

export const concOf = (raw: string): number | null => {
    const n = Number.parseInt(raw, 10);
    if (!Number.isFinite(n) || n <= 0) return null;
    return Math.min(MAX_CONC, n);
};

export const blankModel = (): ChannelModel => ({
    model: "",
    redirect_model: "",
    enabled: true,
    max_concurrency: null,
    reasoning_effort: "",
});

export const writeOf = (c: Channel): ChannelWrite => ({
    id: c.id,
    name: c.name,
    preset: c.preset,
    base_url: c.base_url,
    protocol: c.protocol,
    models: c.models.map((m) => ({ ...m })),
    priority: c.priority,
    max_concurrency: c.max_concurrency ?? null,
    enabled: c.enabled,
});

export const draftOf = (c: Channel): Draft => ({
    id: c.id,
    name: c.name,
    preset: c.preset,
    base_url: c.base_url,
    protocol: c.protocol,
    models: c.models.map((m) => ({ ...m })),
    enabled: c.enabled,
    priority: c.priority,
    max_concurrency: c.max_concurrency ?? null,
    cred: c.key_env ? "env" : "key",
    api_key: "",
    key_env: c.key_env,
    clear_credentials: false,
});

export const blankDraft = (): Draft => ({
    id: "",
    name: "",
    preset: "custom",
    base_url: "",
    protocol: "auto",
    models: [],
    enabled: true,
    priority: 0,
    max_concurrency: null,
    cred: "key",
    api_key: "",
    key_env: "",
    clear_credentials: false,
});

/** 草稿 → 写行：空名行丢弃、按本地名去重保序、≤8 截断；clear_credentials 显式透传 */
export const draftToWrite = (d: Draft): ChannelWrite => {
    const seen = new Set<string>();
    const models: ChannelModel[] = [];
    for (const m of d.models) {
        const name = m.model.trim();
        const red = (m.redirect_model ?? "").trim();
        if (!name || seen.has(name)) continue;
        seen.add(name);
        models.push({
            model: name,
            redirect_model: red === name ? "" : red,
            enabled: m.enabled,
            max_concurrency: m.max_concurrency,
            reasoning_effort: m.reasoning_effort ?? "",
        });
    }
    return {
        id: d.id || undefined,
        name: d.name.trim(),
        preset: d.preset,
        base_url: d.base_url.trim(),
        protocol: d.protocol,
        models: models.slice(0, MAX_MODELS),
        priority: d.priority,
        max_concurrency: d.max_concurrency,
        enabled: d.enabled,
        api_key: d.clear_credentials
            ? ""
            : d.cred === "key"
              ? d.api_key.trim()
              : "",
        key_env: d.clear_credentials
            ? ""
            : d.cred === "env"
              ? d.key_env.trim()
              : "",
        ...(d.clear_credentials ? { clear_credentials: true } : {}),
    };
};

export const chipText = (m: ChannelModel): string =>
    m.redirect_model ? `${m.model}(${m.redirect_model})` : m.model;

export const stripPrefix = (name: string): string => {
    const i = name.lastIndexOf("/");
    return i >= 0 ? name.slice(i + 1) : name;
};

/** 批处理转小写：保留 ...m（不抹 reasoning_effort / enabled / max_concurrency） */
export const lowerModel = (m: ChannelModel): ChannelModel => ({
    ...m,
    model: m.model.toLowerCase(),
    redirect_model: (m.redirect_model ?? "").toLowerCase(),
});

const VERDICT_CLASS: Record<string, string> = {
    ok: "ok",
    usable: "ok",
    placeholder_lost: "warn",
    no_cjk: "warn",
    empty: "warn",
    no_models_dir: "warn",
    skipped: "",
};

export const verdictCls = (v: string): string => VERDICT_CLASS[v] ?? "bad";
export const verdictText = (v: string): string =>
    t.settings.channels.verdicts[v] ?? v;

export const credText = (c: Channel): string => {
    const ep = t.settings.channels;
    if (c.has_api_key) return ep.credKeySet;
    if (c.key_env)
        return fmt(c.has_env_key ? ep.credEnvSet : ep.credEnvUnset, {
            name: c.key_env,
        });
    return ep.credNone;
};

export const localTime = (value: string | number) =>
    new Date(value).toLocaleString(undefined, {
        month: "numeric",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
    });
export const probeAt = (r?: ProbeReport | null): string => {
    const at = r?.at ?? "";
    return at ? localTime(at) : "";
};

/** 路由选择器编码："auto" | "{cid}|{model}" */
export const routeSelOf = (r: ChannelRoute | undefined): string => {
    const cid = r?.channel_id ?? "auto";
    const model = r?.model ?? "";
    if (!r || cid === "auto") return model ? `auto|${model}` : "auto";
    return `${cid}|${model}`;
};

export const routeSelPick = (v: string): [string, string] => {
    if (v === "auto") return ["auto", ""];
    const i = v.indexOf("|");
    return i < 0 ? [v, ""] : [v.slice(0, i), v.slice(i + 1)];
};

/** 仅允许已启用渠道 + 已启用模型命中真实 option；停用模型走合成 disabled 回显 */
export const routeSelKnown = (
    r: ChannelRoute | undefined,
    channels: Channel[],
): boolean => {
    const v = routeSelOf(r);
    if (v === "auto") return true;
    const [cid, model] = routeSelPick(v);
    const c = channels.find((x) => x.id === cid && x.enabled);
    if (!c) return false;
    return model === "" || c.models.some((m) => m.enabled && m.model === model);
};
