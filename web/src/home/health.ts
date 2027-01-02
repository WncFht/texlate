// health —— Home 后端健康面：TTL 门下的挂载首查（reader 往返重挂载不再
// 每趟重打）+ 不健康 30s 一拍自动复测（服务重启后页面自愈，不用手刷；
// ok 即停摆不空打端点）。手动「重试」钮走同一检查路径。

import { createSignal } from "solid-js";
import { api, type Health } from "../api/client";

const HOME_TTL_MS = 30_000;
let lastHealthAt = 0;
let activeCheck: Promise<void> | null = null;
const [health, setHealth] = createSignal<Health | null>(null);
const [healthPending, setHealthPending] = createSignal(true);
// 活跃实例的定时器挂载回调集合：快速卸载/重挂载时旧 check 结案也能唤醒新实例的自动复测定时器
const healthListeners = new Set<() => void>();

let inFlightHealth: Promise<Health | null> | null = null;
let reqSeq = 0;

export { health };

/**
 * 并发去重拉取 /api/health：多个调用方（Home 健康探测、settingsStore.refresh）
 * 共享同一在途请求；单调 reqSeq 防止较早响应覆盖较新快照。
 */
export function fetchHealthShared(): Promise<Health | null> {
    if (inFlightHealth) return inFlightHealth;
    const seq = ++reqSeq;
    const p = api
        .health()
        .then((res) => {
            if (seq === reqSeq) {
                setHealth(res);
                setHealthPending(false);
            }
            return res;
        })
        .catch(() => {
            if (seq === reqSeq) {
                setHealth(null);
                setHealthPending(false);
            }
            return null;
        })
        .finally(() => {
            if (inFlightHealth === p) inFlightHealth = null;
        });
    inFlightHealth = p;
    return p;
}

/** 强制刷新共享健康快照（安装工具或保存渠道后即时同步就绪态）。 */
export function refreshHealthNow(): Promise<Health | null> {
    lastHealthAt = Date.now();
    inFlightHealth = null;
    return fetchHealthShared();
}

function runHealthCheck(): Promise<void> {
    if (activeCheck) return activeCheck;
    activeCheck = (async () => {
        try {
            await fetchHealthShared();
        } finally {
            activeCheck = null;
            for (const fn of healthListeners) fn();
        }
    })();
    return activeCheck;
}

export function createHomeHealth() {
    let healthTimer = 0;
    let disposed = false;

    const armTimer = () => {
        window.clearInterval(healthTimer);
        healthTimer =
            !disposed && !healthPending() && !health()?.ok
                ? window.setInterval(() => void runHealthCheck(), HOME_TTL_MS)
                : 0;
    };

    const ensureSubscribed = () => {
        if (!disposed) healthListeners.add(armTimer);
    };

    /** 挂载入口——TTL 窗内不重打，但若处于不健康态仍须重启 30s 自动复测定时器 */
    const ensure = () => {
        ensureSubscribed();
        const now = Date.now();
        if (now - lastHealthAt <= HOME_TTL_MS) {
            if (!healthPending() && !health()?.ok) armTimer();
            return;
        }
        lastHealthAt = now;
        void runHealthCheck();
    };

    /** 手动重试：回 pending 态走同一检查路径；重置 TTL 窗 */
    const recheck = () => {
        ensureSubscribed();
        lastHealthAt = Date.now();
        setHealthPending(true);
        void runHealthCheck();
    };

    /** local 形态 health.compilers 可用数/总数；server 形态无 compilers → "" */
    const compilersStat = () => {
        const h = health();
        if (h?.mode !== "local") return "";
        const vals = Object.values(h.compilers);
        return `${vals.filter(Boolean).length}/${vals.length}`;
    };

    const dispose = () => {
        disposed = true;
        healthListeners.delete(armTimer);
        window.clearInterval(healthTimer);
    };

    return { health, healthPending, ensure, recheck, compilersStat, dispose };
}

export type HomeHealth = ReturnType<typeof createHomeHealth>;
