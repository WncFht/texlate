// reader_e2e —— 参数化阅读器核心端到端校验（收敛原 19 个一次性探针脚本）。
// 覆盖：直连 pdfjs-dist@6.3 渲染（.pdf-stage > .pdf-container > .pdfViewer）、
// 懒渲染缩略图条（<Show when={tab==='thumbs'}>）、双栏同步滚动单调性、
// 快捷键/帮助浮层单一 EscStack 塌层、以及色板切换与 none 还原。
//
// 用法：
//   WEB_BASE=http://127.0.0.1:5199 TASK=t_0000000000000a01 node scripts/reader_e2e.mjs

import { check, launch, results } from "./lib/pwkit.mjs";

const BASE = process.env.WEB_BASE ?? "http://127.0.0.1:5199";
const TASK = process.env.TASK ?? "t_0000000000000a01";

const browser = await launch({ args: ["--no-sandbox"], tmp: true });
const page = await browser.newPage({ viewport: { width: 1360, height: 860 } });

const errors = [];
page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
page.on("console", (m) => {
    if (m.type() === "error" && !/Failed to load resource/.test(m.text())) {
        errors.push(`console: ${m.text()}`);
    }
});

await page.goto(`${BASE}/#/reader/${TASK}`, { waitUntil: "domcontentloaded" });
await page.waitForSelector(".reader-toolbar", { timeout: 20000 });
await page.waitForSelector(".pdf-stage > .pdf-container > .pdfViewer .page", {
    timeout: 30000,
});
await page.waitForTimeout(800);

// 1. 直连 pdfjs-dist@6.3 容器契约（零 @pdfslick 遗留类）
const dom = await page.evaluate(() => ({
    stages: document.querySelectorAll(
        ".pdf-stage > .pdf-container > .pdfViewer",
    ).length,
    pages: document.querySelectorAll(".pdfViewer .page").length,
    legacy: document.querySelectorAll(
        ".pdfSlickContainer, .pdfSlickViewer, .pdfSlickThumbHolder",
    ).length,
    thumbsMountedBeforeOpen: document.querySelectorAll(".thumb-item").length,
}));
check(
    "直连 pdfjs-dist@6.3 容器结构",
    dom.stages >= 1 && dom.pages >= 1 && dom.legacy === 0,
    JSON.stringify(dom),
);
check(
    "缩略图未打开前零挂载（消除 aside[hidden] hack）",
    dom.thumbsMountedBeforeOpen === 0,
    `count=${dom.thumbsMountedBeforeOpen}`,
);

// 2. 打开缩略图侧栏 → IntersectionObserver 懒渲染 canvas
const thumbBtn = page.locator(".pane .pane-rail button").first();
await thumbBtn.click();
await page.waitForSelector(".thumb-item canvas", { timeout: 10000 });
const thumbCount = await page.locator(".thumb-item canvas").count();
check("缩略图按需挂载并渲染 canvas", thumbCount > 0, `${thumbCount} 张`);
await thumbBtn.click();

// 3. 双栏滚动单调性（验证 P0 #2 无 0.98→0.02 跳回）
const containers = await page.locator(".pdf-container").count();
if (containers >= 2) {
    const scrollSamples = await page.evaluate(async () => {
        const [a, b] = [...document.querySelectorAll(".pdf-container")];
        const maxA = Math.max(0, a.scrollHeight - a.clientHeight);
        const ys = [];
        for (const frac of [0.1, 0.25, 0.4, 0.6, 0.8]) {
            a.scrollTop = Math.round(maxA * frac);
            await new Promise((r) => setTimeout(r, 180));
            ys.push(b.scrollTop);
        }
        return ys;
    });
    let mono = true;
    for (let i = 1; i < scrollSamples.length; i++) {
        if (scrollSamples[i] + 40 < scrollSamples[i - 1]) mono = false;
    }
    check(
        "双栏同步滚动单调不回弹",
        mono,
        `dstTops=[${scrollSamples.join(",")}]`,
    );
}

// 4. 统一 EscStack：? 打开帮助 → Esc 关闭
await page.keyboard.press("?");
await page.waitForSelector(".kbd-help", { timeout: 3000 });
await page.keyboard.press("Escape");
await page.waitForTimeout(200);
check(
    "EscStack 塌层关闭帮助浮层",
    (await page.locator(".kbd-help").count()) === 0,
);

// 5. 色板切换与 none 还原（验证 P0 #6 Blender detach）
const themeSelect = page.locator(".reader-toolbar select[aria-label]").last();
await themeSelect.selectOption("sepia");
await page.waitForTimeout(400);
const sepiaBg = await page.evaluate(() =>
    getComputedStyle(document.querySelector(".pdfViewer"))
        .getPropertyValue("--page-bg-color")
        .trim(),
);
await themeSelect.selectOption("none");
await page.waitForTimeout(400);
const noneBg = await page.evaluate(() =>
    getComputedStyle(document.querySelector(".pdfViewer"))
        .getPropertyValue("--page-bg-color")
        .trim(),
);
check(
    "纸面色板切换 sepia → none 正常还原",
    sepiaBg === "#f4ecd8" && noneBg === "#fff",
    `sepia=${sepiaBg} none=${noneBg}`,
);

check("零 console/pageerror", errors.length === 0, errors.join(" | "));
await browser.close();

const fails = results.filter((r) => !r.ok);
console.log(`\n${results.length - fails.length}/${results.length} PASS`);
process.exit(fails.length ? 1 : 0);
