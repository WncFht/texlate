// health —— Home 后端健康面：TTL 门下的挂载首查（reader 往返重挂载不再
// 每趟重打）+ 不健康 30s 一拍自动复测（服务重启后页面自愈，不用手刷；
// ok 即停摆不空打端点）。手动「重试」钮走同一检查路径。

import { createSignal } from "solid-js";
import { api, isLocalHealth, type Health } from "../api/client";

const HOME_TTL_MS = 30_000;
let lastHealthAt = 0;
const [health, setHealth] = createSignal<Health | null>(null);
const [healthPending, setHealthPending] = createSignal(true);

export function createHomeHealth() {
    let healthTimer = 0;
    let disposed = false;

    const armTimer = () => {
        window.clearInterval(healthTimer);
        healthTimer =
            !disposed && !health()?.ok
                ? window.setInterval(() => void check(), HOME_TTL_MS)
                : 0;
    };

    const check = async () => {
        try {
            setHealth(await api.health());
        } catch {
            setHealth(null);
        }
        setHealthPending(false);
        armTimer();
    };

    /** 挂载入口——TTL 窗内不重打，但若处于不健康态仍须重启 30s 自动复测定时器 */
    const ensure = () => {
        const now = Date.now();
        if (now - lastHealthAt <= HOME_TTL_MS) {
            if (!healthPending() && !health()?.ok) armTimer();
            return;
        }
        lastHealthAt = now;
        void check();
    };

    /** 手动重试：回 pending 态走同一检查路径；重置 TTL 窗 */
    const recheck = () => {
        lastHealthAt = Date.now();
        setHealthPending(true);
        void check();
    };

    /** local 形态 health.compilers 可用数/总数；server 形态无 compilers → "" */
    const compilersStat = () => {
        const h = health();
        if (!isLocalHealth(h)) return "";
        const vals = Object.values(h.compilers);
        return `${vals.filter(Boolean).length}/${vals.length}`;
    };

    const dispose = () => {
        disposed = true;
        window.clearInterval(healthTimer);
    };

    return { health, healthPending, ensure, recheck, compilersStat, dispose };
}

export type HomeHealth = ReturnType<typeof createHomeHealth>;
