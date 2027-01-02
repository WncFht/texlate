// 服务端任务策略、渠道配置以及本地阅读操作偏好。界面与纸色由 theme/preferences 管理。

import { createSignal } from "solid-js";
import { fetchHealthShared, health, refreshHealthNow } from "../home/health";
import {
    api,
    ApiError,
    type ChannelModel,
    type ChannelPreset,
    type ChannelRoute,
    type ChannelsView,
    type ChannelWrite,
    type ProbeReport,
    type Settings,
} from "../api/client";

const [settings, setSettings] = createSignal<Settings | null>(null);
const [loaded, setLoaded] = createSignal(false);
/** 服务端形态标志（h.mode !== "local"）：为 true 时只读禁用服务端策略字段并跳过 /api/channels */
const [serverMode, setServerMode] = createSignal(false);

// ---- 渠道（channels.json UI 面；local 形态限定）----
// server 形态整面 403：channelsOff 置位后 Settings 页隐藏整块。
const [channels, setChannels] = createSignal<ChannelsView | null>(null);
const [channelsOff, setChannelsOff] = createSignal(false);
// 服务商预设目录——新建渠道预填面；拉过一次即驻留（静态目录）
const [channelPresets, setChannelPresets] = createSignal<ChannelPreset[]>([]);

function createStoredBool(key: string): [() => boolean, (on: boolean) => void] {
    let init = true;
    try {
        const v = localStorage.getItem(key);
        if (v === "0" || v === "off" || v === "false") init = false;
    } catch {
        /* localStorage 禁用/node 环境 */
    }
    const [sig, setSig] = createSignal<boolean>(init);
    return [
        sig,
        (on: boolean) => {
            setSig(on);
            try {
                localStorage.setItem(key, on ? "1" : "0");
            } catch {
                /* localStorage 禁用/node 环境 */
            }
        },
    ];
}

// 划词浮条与句级双语对位总开关（默认开，保持现有 localStorage 键名不变）
const [floatbar, setFloatbar] = createStoredBool("texlate-floatbar");
const [sentAlign, setSentAlign] = createStoredBool("texlate-sent-align");

export const settingsStore = {
    settings,
    loaded,
    serverMode,
    floatbar,
    sentAlign,
    channels,
    channelsOff,
    channelPresets,

    setFloatbar,
    setSentAlign,

    async refresh() {
        // 先经 /api/health 判别 local vs server 形态：server 形态跳过 /api/channels（避免无谓 403），
        // 且标志 serverMode 供 Settings 页只读禁用后端持久化字段。
        try {
            const h = await fetchHealthShared();
            const isServer = h !== null && h.mode !== "local";
            setServerMode(isServer);
            if (isServer) {
                setChannelsOff(true);
                setChannels(null);
                setSettings(await api.getSettings());
            } else {
                const [s] = await Promise.all([
                    api.getSettings(),
                    this.refreshChannels().catch(() => {}),
                ]);
                setSettings(s);
            }
        } catch {
            /* 页面层按 settings()==null 自行提示 */
        } finally {
            setLoaded(true);
        }
    },

    async save(patch: Settings) {
        const next = await api.putSettings(patch);
        // ignored 仅在有丢弃字段时才下发——浅合并会让上一轮的非空值挂留，
        // 显式归一到本轮回执
        setSettings((cur) => ({
            ...cur,
            ...next,
            ignored: next.ignored ?? [],
        }));
        return next;
    },

    /** local 模式下的完整健康快照（非 local 或尚未拉取返回 null） */
    localHealth() {
        const h = health();
        return h?.mode === "local" ? h : null;
    },

    /** local 模式下的启动环境变量覆盖状态 */
    envOverride() {
        const h = health();
        return h?.mode === "local" ? (h.env_override ?? null) : null;
    },

    /** 渠道路由对下一请求决议出的上游线名（未加载/无决议 → ""） */
    routedModel() {
        const ov = this.envOverride();
        if (ov?.active) return ov.effective_model;
        return channels()?.active_model ?? "";
    },

    /**
     * 凭证门判据（cite-translate/Home 软提示共用）——`false` 才闸：
     * channels 未加载或 403（server 形态）→ undefined 放行，交给
     * 401/needs_auth 回执面；env 覆盖时以 /api/health ready.credential 为准。
     */
    hasCredential(): boolean | undefined {
        if (channelsOff()) return undefined;
        const lh = this.localHealth();
        if (lh?.env_override?.active && lh.ready) return lh.ready.credential;
        const v = channels();
        if (!v) return undefined;
        return v.active_id !== "";
    },

    /** 渠道表拉取：403（server 形态）→ channelsOff 置位走隐藏，非 403 上抛 */
    async refreshChannels() {
        try {
            setChannels(await api.getChannels());
            setChannelsOff(false);
        } catch (e) {
            if (e instanceof ApiError && e.status === 403) {
                setChannelsOff(true);
                setChannels(null);
                return;
            }
            setChannelsOff(false);
            throw e;
        }
    },

    /** 整表替换写——回包即新视图直接落 store；route 缺省承旧 */
    async saveChannels(rows: ChannelWrite[], route?: ChannelRoute) {
        const v = await api.putChannels(rows, route);
        setChannels(v);
        void refreshHealthNow();
        return v;
    },

    /** 路由选择写（POST /channels/route）——渠道表不动，回包落 store */
    async setChannelRoute(route: ChannelRoute) {
        const v = await api.setChannelRoute(route);
        setChannels(v);
        void refreshHealthNow();
        return v;
    },

    /** 服务商预设目录——幂等懒拉（目录静态，失败留空不阻塞表单） */
    async refreshChannelPresets() {
        if (channelPresets().length) return;
        try {
            const r = await api.getChannelPresets();
            setChannelPresets(r.presets);
        } catch {
            /* 预设拉取失败 → 面板回落纯手工表单 */
        }
    },

    /**
     * 探针（渠道条目路：{id}——裸端点路是 exfil 闸内操作走 probeChannelBare）。
     * ``models`` 给本地名子集 → 逐模型测（服务端 merge 语义，未探保留旧 verdict）。
     */
    async probeChannel(id: string, models?: string[]): Promise<ProbeReport> {
        const r = await api.probeChannel(
            models === undefined ? { id } : { id, models },
        );
        await this.refreshChannels().catch(() => {
            /* last_probe 已钉回渠道；刷新失败由下次进入补齐 */
        });
        return r;
    },

    /** 裸端点探测：草稿态按表单现值测（必须显式 api_key——exfil 闸），不钉渠道 */
    async probeChannelBare(req: {
        base_url: string;
        api_key: string;
        protocol?: string;
        models?: ChannelModel[];
    }): Promise<ProbeReport> {
        return api.probeChannel(req);
    },
};
