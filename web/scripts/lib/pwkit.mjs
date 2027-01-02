// verify/shot 脚本公共 bootstrap：chromium 探测 + launch + 临时目录 +
// opt-in 截图（--shots）+ 统一错误监听 + PASS/FAIL 计数。

import { existsSync, mkdtempSync, readdirSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright-core";

export const findChromium = () => {
    const root = join(homedir(), ".cache/ms-playwright");
    const dirs = readdirSync(root)
        .filter((x) => x.startsWith("chromium-"))
        .sort()
        .reverse();
    for (const d of dirs) {
        for (const rel of ["chrome-linux64/chrome", "chrome-linux/chrome"]) {
            const p = join(root, d, rel);
            if (existsSync(p)) return p;
        }
    }
    throw new Error(`no chromium under ${root} — set PW_EXE`);
};

export const EXE = process.env.PW_EXE ?? findChromium();

// 统一落 os.tmpdir()，避免仓库内 web/scripts/shots/、tmp/ 泄漏。
export const SAVE_SHOTS = process.argv.includes("--shots");
let shotsDir = null;
export const saveShot = async (page, name) => {
    if (!SAVE_SHOTS) return;
    if (!shotsDir) {
        shotsDir = mkdtempSync(join(tmpdir(), "texlate-pw-shots-"));
        console.log(`INFO  shots → ${shotsDir}`);
    }
    await page.screenshot({ path: join(shotsDir, name) });
};

export const launch = ({ args = [], ...rest } = {}) =>
    chromium.launch({
        executablePath: EXE,
        args,
        ...rest,
    });

// 设计内错误响应豁免表（按 URL pathname + 状态码，逐条注明出处）：
// - /api/task/{id}/reader 404：doc 类任务无在线对照视图，前端转产物面板
// - /api/files/{id}/dual.json 404：loadReader 探测对照数据，缺席走空窗格
// - /api/files/{id}/*.pdf 404：非 done 任务窗格探针（仅限 .pdf，不豁免其他产物）
// - /api/discover/{og,overview}/* 404：机会型缩略图/导读缺失（核心 feed/search 不豁免）
// - /api/task/{id}/refs/kept 404：mock 未覆盖 kept 收藏面——前端容错空集
export const EXEMPT_RESPONSES = [
    [/\/api\/task\/[^/]+\/reader$/, "404"],
    [/\/api\/files\/[^/]+\/dual\.json$/, "404"],
    [/\/api\/files\/[^/]+\/[^/]+\.pdf$/, "404"],
    [/\/api\/discover\/(?:og|overview)\//, "404"],
    [/\/api\/task\/[^/]+\/refs\/kept$/, "404"],
];

const pathnameOf = (url) => {
    try {
        return new URL(url, "http://localhost").pathname;
    } catch {
        return url;
    }
};

export const exemptResponse = (url, status) => {
    const path = pathnameOf(url);
    return EXEMPT_RESPONSES.some(
        ([re, st]) => re.test(path) && String(status) === st,
    );
};

const isExemptResourceConsole = (m, text) => {
    if (!/Failed to load resource/.test(text)) return false;
    const status = text.match(/status of (\d{3})\b/)?.[1];
    const url = m.location()?.url ?? "";
    return Boolean(status && url && exemptResponse(url, status));
};

/** 收集 pageerror、requestfailed、非豁免 console.error 及非豁免 4xx/5xx response。 */
export const watchErrors = (page, errs, { ignoreConsole = [] } = {}) => {
    page.on("pageerror", (e) => errs.push(`pageerror: ${e.message}`));
    page.on("requestfailed", (req) => {
        const reason = req.failure()?.errorText ?? "unknown";
        if (reason === "net::ERR_ABORTED") return;
        errs.push(`requestfailed: ${reason} ${req.url()}`);
    });
    page.on("console", (m) => {
        if (m.type() !== "error") return;
        const text = m.text();
        if (isExemptResourceConsole(m, text)) return;
        if (ignoreConsole.some((re) => re.test(text))) return;
        errs.push(text);
    });
    page.on("response", (r) => {
        const s = r.status();
        if (s >= 400 && !exemptResponse(r.url(), s))
            errs.push(`${s} ${r.url()}`);
    });
};

export const results = [];
export const check = (name, ok, detail = "") => {
    results.push({ name, ok });
    console.log(
        `${ok ? "PASS" : "FAIL"}  ${name}${detail ? `  — ${detail}` : ""}`,
    );
};
