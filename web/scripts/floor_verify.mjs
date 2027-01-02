// floor_verify —— web 前端「验收地板」（motion-web verify_case.py 移植，
// 剪裁到 app UI）。腿腿分立 PASS/WARN/FAIL，不合成分数——复合质量分
// 会把「不喜欢」变成「测试通过」，比没测更糟（verification-harness §0）。
//
// 轻路由腿（#/ #/tasks #/discover #/settings，每条编码一个具体投诉）：
//   errors    加载+驻留期 pageerror/console.error → FAIL
//   overflow  320/375/414/768/1440 任一档横向溢出 → FAIL
//   tokens    样式表 var(--x) 无 fallback 引用但 --x 无定义 → FAIL
//             （stray */ 吞掉 :root 块、clamp + 缺空格丢声明同款死法）
//   ground    html/body 计算底色全透明 → WARN（app 可在 wrapper 上画）
//   landmark  main/[role=main] 缺失或 h1 ≠ 1 → WARN
//   live      真 wheel 无可滚区 + 真 hover 首个可交互件无响应 → WARN
// reader 模式（--reader [taskId]，默认 mock 种子 t_0000000000000a01）追加：
//   errors    reader 路由无 pageerror / console.error
//   viewer    直连 pdfjs-dist@6.3 容器（.pdf-stage > .pdf-container > .pdfViewer）或 DOM/HTML 窗格就位
//   thumbs    缩略图未打开前零挂载，打开后按需渲染 canvas
//   sync      双栏同步滚动单调不回弹
//   esc       ? 打开帮助浮层后 Escape 塌层关闭
//   palette   纸面色板切换 sepia → none 正常还原
//   overflow  桌面 1280px 无横向溢出
// theme 模式（--theme）追加真实浏览器计算的主题令牌校验：
//   <palette>-<scheme>  data-palette/data-theme/color-scheme、meta[theme-color]、
//                       表面亮度单调性（subtle < canvas < surface）及 7 个 color-mix()
//                       派生令牌（bg-hover/bg-active/ring/*-soft）的实测 RGB/alpha
//
// 用法（web/scripts/ 下）：
//   先起后端（`uv run texlate web`）+ `npm run dev`（端口 5199），再 node scripts/floor_verify.mjs
//   node scripts/floor_verify.mjs --reader t_xxx        # + reader 腿
//   node scripts/floor_verify.mjs --theme               # + theme color-mix() 腿
//   WEB_BASE=http://127.0.0.1:8765 node scripts/floor_verify.mjs --reader t_xxx --theme
//   PW_EXE 覆盖 chromium（默认探测 ~/.cache/ms-playwright/chromium-*/）。

import { launch, watchErrors } from "./lib/pwkit.mjs";

const BASE = process.env.WEB_BASE ?? "http://localhost:5199";
const ridx = process.argv.indexOf("--reader");
const rNext = ridx < 0 ? undefined : process.argv[ridx + 1];
const READER =
    ridx < 0
        ? null
        : rNext && !rNext.startsWith("--")
          ? rNext
          : "t_0000000000000a01";
const THEME = process.argv.includes("--theme");

let fails = 0;
const leg = (route, name, state, detail = "") => {
    if (state === "FAIL") fails++;
    console.log(
        `${state.padEnd(4)}  ${route.padEnd(9)} ${name.padEnd(9)} ${detail}`,
    );
};

const ROUTES = [
    ["home", "#/"],
    ["tasks", "#/tasks"],
    ["discover", "#/discover"],
    ["settings", "#/settings"],
];
const WIDTHS = [320, 375, 414, 768, 1440];

// tokens 归属判定——var(--x) 无 fallback 引用且 --x 无定义时，若引用全部
// 来自 vendored 样式表（data-vite-dev-id/href 含 node_modules/pdf_viewer），
// 是上游 pdfjs-dist 主题钩子（宿主负责按需覆写）→ WARN 豁免；
// 只要有一处来自 app 样式 → FAIL（stray */ 吞 :root / clamp 缺空格丢声明）。
const VENDOR_ORIGIN = /node_modules|pdf_viewer/;

const parseColor = (raw) => {
    const s = (raw ?? "").trim();
    const hex = s.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
    if (hex) {
        const h =
            hex[1].length === 3
                ? [...hex[1]].map((c) => c + c).join("")
                : hex[1];
        return [
            parseInt(h.slice(0, 2), 16),
            parseInt(h.slice(2, 4), 16),
            parseInt(h.slice(4, 6), 16),
            1,
        ];
    }
    const nums = s.match(/-?\d+(?:\.\d+)?/g)?.map(Number);
    if (!nums || nums.length < 3) return null;
    if (/^color\(srgb\s/i.test(s)) {
        return [nums[0] * 255, nums[1] * 255, nums[2] * 255, nums[3] ?? 1];
    }
    return [nums[0], nums[1], nums[2], nums[3] ?? 1];
};
const rgbNear = (a, b, tol = 3) =>
    a &&
    b &&
    Math.abs(a[0] - b[0]) <= tol &&
    Math.abs(a[1] - b[1]) <= tol &&
    Math.abs(a[2] - b[2]) <= tol;

const browser = await launch({ args: ["--no-sandbox"] });
try {
    /** 每路由共享的页面级腿。 */
    async function floorLegs(route, hash) {
        const page = await browser.newPage({
            viewport: { width: 1280, height: 800 },
        });
        const errs = [];
        watchErrors(page, errs);
        try {
            await page.goto(`${BASE}/${hash}`, {
                waitUntil: "domcontentloaded",
                timeout: 15000,
            });
            await page.waitForTimeout(1500);
        } catch (e) {
            leg(route, "load", "FAIL", `goto ${hash}: ${e.message}`);
            await page.close();
            return;
        }

        leg(
            route,
            "errors",
            errs.length ? "FAIL" : "PASS",
            errs.slice(0, 3).join(" | ") || "clean",
        );

        // overflow——逐档宽度，documentElement/body 双测防 overflow-x:hidden 遮丑
        const badW = [];
        for (const w of WIDTHS) {
            await page.setViewportSize({ width: w, height: 800 });
            await page.waitForTimeout(300);
            const ov = await page.evaluate(
                () =>
                    Math.max(
                        document.documentElement.scrollWidth,
                        document.body?.scrollWidth ?? 0,
                    ) - innerWidth,
            );
            if (ov > 1) badW.push(`${w}px +${ov}`);
        }
        await page.setViewportSize({ width: 1280, height: 800 });
        await page.waitForTimeout(200);
        leg(
            route,
            "overflow",
            badW.length ? "FAIL" : "PASS",
            badW.length ? badW.join(" ") : `${WIDTHS.length} 档无横溢`,
        );

        // tokens——无 fallback 的 var() 引用按样式表归属：
        // dev 下 vite 给 <style> 打 data-vite-dev-id 源路径；build 产物用 href。
        const tk = await page.evaluate((vendorRe) => {
            const vend = new RegExp(vendorRe);
            const origin = (s) =>
                s.ownerNode?.dataset?.viteDevId ?? s.href ?? "(inline)";
            const usedBy = new Map(); // var → Set<origin>
            const defined = new Set();
            const walk = (rs, org) => {
                for (const r of rs) {
                    if (r.cssRules?.length) walk(r.cssRules, org);
                    const css = r.cssText ?? "";
                    for (const m of css.matchAll(
                        /var\(\s*(--[\w-]+)\s*(\)|,)/g,
                    )) {
                        if (m[2] === ")") {
                            if (!usedBy.has(m[1])) usedBy.set(m[1], new Set());
                            usedBy.get(m[1]).add(org);
                        }
                    }
                    for (const m of css.matchAll(/(--[\w-]+)\s*:/g)) {
                        defined.add(m[1]);
                    }
                }
            };
            for (const s of document.styleSheets) {
                const org = origin(s);
                try {
                    walk(s.cssRules, org);
                } catch {
                    /* 跨域样式表跳过 */
                }
            }
            const missing = [];
            const vendored = [];
            for (const [v, orgs] of usedBy) {
                if (defined.has(v)) continue;
                ([...orgs].every((o) => vend.test(o))
                    ? vendored
                    : missing
                ).push(v);
            }
            return {
                missing,
                vendored,
                used: usedBy.size,
                defined: defined.size,
            };
        }, VENDOR_ORIGIN.source);
        leg(
            route,
            "tokens",
            tk.missing.length ? "FAIL" : "PASS",
            tk.missing.length
                ? `未定义引用 ${tk.missing.slice(0, 5).join(" ")}`
                : `${tk.used} 引用 / ${tk.defined} 定义` +
                      (tk.vendored.length
                          ? `（vendored 钩子豁免 ${tk.vendored.length}）`
                          : ""),
        );

        const g = await page.evaluate(() => {
            const bg = (el) => getComputedStyle(el).backgroundColor;
            const t = (c) => c === "transparent" || c === "rgba(0, 0, 0, 0)";
            return {
                html: bg(document.documentElement),
                body: bg(document.body),
                clear: t(bg(document.documentElement)) && t(bg(document.body)),
            };
        });
        leg(
            route,
            "ground",
            g.clear ? "WARN" : "PASS",
            g.clear ? "html/body 全透明——底色得有人画" : `body ${g.body}`,
        );

        const lm = await page.evaluate(() => ({
            main: document.querySelectorAll('main, [role="main"]').length,
            h1: document.querySelectorAll("h1").length,
        }));
        leg(
            route,
            "landmark",
            lm.main === 0 || lm.h1 !== 1 ? "WARN" : "PASS",
            `main×${lm.main} h1×${lm.h1}`,
        );

        // live——真滚轮必须滚得动某个区；真 hover 首个可交互件须有样式响应
        const scrollable = await page.evaluate(() => {
            const cands = [
                document.scrollingElement,
                ...document.querySelectorAll(
                    ".scroll, [class*='scroll'], .pane, main, .list, " +
                        "[style*='overflow']",
                ),
            ];
            for (const el of cands) {
                if (
                    el instanceof HTMLElement &&
                    el.scrollHeight > el.clientHeight + 10
                ) {
                    const r = el.getBoundingClientRect();
                    if (r.width && r.height)
                        return {
                            x: r.x + r.width / 2,
                            y: r.y + r.height / 2,
                        };
                }
            }
            return null;
        });
        let wheelOk = false;
        if (scrollable) {
            const before = await page.evaluate(() => ({
                y: scrollY,
                tops: [
                    ...document.querySelectorAll(
                        ".scroll, [class*='scroll'], .pane, main",
                    ),
                ]
                    .filter((e) => e.scrollHeight > e.clientHeight + 10)
                    .map((e) => e.scrollTop)
                    .join(","),
            }));
            await page.mouse.move(scrollable.x, scrollable.y);
            await page.mouse.wheel(0, 360);
            await page.waitForTimeout(350);
            const after = await page.evaluate(() => ({
                y: scrollY,
                tops: [
                    ...document.querySelectorAll(
                        ".scroll, [class*='scroll'], .pane, main",
                    ),
                ]
                    .filter((e) => e.scrollHeight > e.clientHeight + 10)
                    .map((e) => e.scrollTop)
                    .join(","),
            }));
            wheelOk = before.y !== after.y || before.tops !== after.tops;
        }
        const hovH = await page.evaluateHandle(() => {
            const el = document.querySelector(
                'button:not([disabled]),a[href],[role="button"],' +
                    "input,select,textarea",
            );
            return el instanceof HTMLElement && el.getBoundingClientRect().width
                ? el
                : null;
        });
        const hovEl = hovH.asElement();
        let hoverOk = false;
        let hovDetail = "无可交互件";
        if (hovEl) {
            const box = await hovEl.boundingBox();
            const snapOf = (h) =>
                h.evaluate((el) => {
                    const cs = getComputedStyle(el);
                    return (
                        `${cs.cursor}|${cs.color}|${cs.backgroundColor}|` +
                        `${cs.textDecorationLine}|${cs.outlineStyle}`
                    );
                });
            const s1 = await snapOf(hovEl);
            await page.mouse.move(
                box.x + box.width / 2,
                box.y + box.height / 2,
            );
            await page.waitForTimeout(250);
            const s2 = await snapOf(hovEl);
            const cursor = await page.evaluate(
                (p) => {
                    const el = document.elementFromPoint(p.x, p.y);
                    const it = el?.closest(
                        'button,a,[role="button"],input,select,textarea',
                    );
                    return it ? getComputedStyle(it).cursor : "";
                },
                { x: box.x + box.width / 2, y: box.y + box.height / 2 },
            );
            // 样式响应，或命中件 pointer cursor——设计好的 affordance 也算响应
            hoverOk = s1 !== s2 || cursor === "pointer";
            hovDetail = s1 !== s2 ? "样式有应" : `cursor=${cursor}`;
        }
        await hovH.dispose();
        leg(
            route,
            "live",
            wheelOk || hoverOk ? "PASS" : "WARN",
            `wheel ${scrollable ? (wheelOk ? "ok" : "无响应") : "无可滚区"} ` +
                `hover ${hoverOk ? "ok" : hovDetail}`,
        );

        await page.close();
    }

    for (const [route, hash] of ROUTES) await floorLegs(route, hash);

    // ---------- theme 模式：真实浏览器 color-mix() RGB 与表面单调性抽检 ----------
    if (THEME) {
        const hexOf = (rgba) =>
            "#" +
            rgba
                .slice(0, 3)
                .map((v) =>
                    Math.round(Math.max(0, Math.min(255, v)))
                        .toString(16)
                        .padStart(2, "0"),
                )
                .join("");
        const relLum = (rgba) => {
            const lin = (v) => {
                const s = v / 255;
                return s <= 0.03928
                    ? s / 12.92
                    : Math.pow((s + 0.055) / 1.055, 2.4);
            };
            return (
                0.2126 * lin(rgba[0]) +
                0.7152 * lin(rgba[1]) +
                0.0722 * lin(rgba[2])
            );
        };

        const THEME_CASES = [
            {
                palette: "studio",
                uiTheme: "auto",
                os: "light",
                scheme: "light",
            },
            { palette: "studio", uiTheme: "auto", os: "dark", scheme: "dark" },
            {
                palette: "classic",
                uiTheme: "light",
                os: "dark",
                scheme: "light",
                hue: "warm",
            },
            {
                palette: "onedark",
                uiTheme: "dark",
                os: "light",
                scheme: "dark",
                hue: "cool",
            },
        ];
        const BASE_VARS = [
            "--bg-subtle",
            "--bg-canvas",
            "--bg-surface",
            "--fg",
            "--accent",
            "--success",
            "--warning",
            "--danger",
        ];
        const MIX_VARS = [
            "--bg-hover",
            "--bg-active",
            "--ring",
            "--accent-soft",
            "--success-soft",
            "--warning-soft",
            "--danger-soft",
        ];

        const themeErrs = [];
        for (const tc of THEME_CASES) {
            const ctx = await browser.newContext({
                colorScheme: tc.os,
                viewport: { width: 1280, height: 800 },
            });
            await ctx.addInitScript(
                ([p, t]) => {
                    localStorage.setItem("texlate-ui-palette", p);
                    localStorage.setItem("texlate-ui-theme", t);
                },
                [tc.palette, tc.uiTheme],
            );
            const page = await ctx.newPage();
            watchErrors(page, themeErrs);
            let probe;
            try {
                await page.goto(`${BASE}/#/`, {
                    waitUntil: "domcontentloaded",
                    timeout: 15000,
                });
                await page.waitForSelector(".topnav", { timeout: 15000 });
                await page.waitForTimeout(250);
                probe = await page.evaluate(
                    ([baseVars, mixVars]) => {
                        const root = document.documentElement;
                        const div = document.createElement("div");
                        div.style.display = "none";
                        document.body.append(div);
                        const resolve = (name) => {
                            div.style.backgroundColor = "";
                            div.style.backgroundColor = `var(${name})`;
                            return getComputedStyle(div).backgroundColor;
                        };
                        const base = Object.fromEntries(
                            baseVars.map((v) => [v, resolve(v)]),
                        );
                        const mixed = Object.fromEntries(
                            mixVars.map((v) => [v, resolve(v)]),
                        );
                        div.remove();
                        return {
                            palette: root.dataset.palette ?? "",
                            theme: root.dataset.theme ?? "",
                            scheme: getComputedStyle(root).colorScheme,
                            meta:
                                document
                                    .querySelector('meta[name="theme-color"]')
                                    ?.getAttribute("content") ?? "",
                            base,
                            mixed,
                        };
                    },
                    [BASE_VARS, MIX_VARS],
                );
            } catch (e) {
                leg(
                    "theme",
                    `${tc.palette}-${tc.scheme}`,
                    "FAIL",
                    `probe failed: ${e.message}`,
                );
                await ctx.close();
                continue;
            }
            await ctx.close();

            const why = [];
            if (probe.palette !== tc.palette)
                why.push(`palette=${probe.palette}≠${tc.palette}`);
            if (probe.theme !== tc.scheme)
                why.push(`theme=${probe.theme}≠${tc.scheme}`);
            if (probe.scheme !== tc.scheme)
                why.push(`color-scheme=${probe.scheme}≠${tc.scheme}`);

            const b = Object.fromEntries(
                BASE_VARS.map((v) => [v, parseColor(probe.base[v])]),
            );
            const canvasHex = b["--bg-canvas"] ? hexOf(b["--bg-canvas"]) : "";
            if (!canvasHex || probe.meta.toLowerCase() !== canvasHex)
                why.push(`meta=${probe.meta}≠${canvasHex}`);
            if (
                !b["--bg-subtle"] ||
                !b["--bg-canvas"] ||
                !b["--bg-surface"] ||
                !(
                    relLum(b["--bg-subtle"]) < relLum(b["--bg-canvas"]) &&
                    relLum(b["--bg-canvas"]) < relLum(b["--bg-surface"])
                )
            ) {
                why.push(
                    `非单调 subtle=${probe.base["--bg-subtle"]} canvas=${probe.base["--bg-canvas"]} surface=${probe.base["--bg-surface"]}`,
                );
            }
            if (
                tc.hue === "warm" &&
                b["--bg-canvas"]?.[0] <= b["--bg-canvas"]?.[2]
            )
                why.push(`canvas 不暖 ${probe.base["--bg-canvas"]}`);
            if (
                tc.hue === "cool" &&
                b["--bg-surface"]?.[2] <= b["--bg-surface"]?.[0]
            )
                why.push(`surface 不冷 ${probe.base["--bg-surface"]}`);

            const isDark = tc.scheme === "dark";
            const softPct = isDark ? 0.1 : 0.08;
            const alphaChecks = [
                ["--bg-hover", "--fg", isDark ? 0.07 : 0.05],
                ["--bg-active", "--fg", isDark ? 0.12 : 0.09],
                ["--ring", "--accent", isDark ? 0.22 : 0.16],
            ];
            for (const [tok, src, expA] of alphaChecks) {
                const raw = probe.mixed[tok];
                const got = parseColor(raw);
                const want = b[src];
                if (
                    !got ||
                    /color-mix/i.test(raw) ||
                    !rgbNear(got, want) ||
                    Math.abs(got[3] - expA) > 0.02
                ) {
                    why.push(
                        `${tok}=${raw} (期望 ${probe.base[src]} @ ${expA})`,
                    );
                }
            }
            const softChecks = [
                ["--accent-soft", "--accent"],
                ["--success-soft", "--success"],
                ["--warning-soft", "--warning"],
                ["--danger-soft", "--danger"],
            ];
            for (const [tok, src] of softChecks) {
                const raw = probe.mixed[tok];
                const got = parseColor(raw);
                const a = b[src];
                const s = b["--bg-surface"];
                const want =
                    a && s
                        ? [
                              a[0] * softPct + s[0] * (1 - softPct),
                              a[1] * softPct + s[1] * (1 - softPct),
                              a[2] * softPct + s[2] * (1 - softPct),
                          ]
                        : null;
                if (
                    !got ||
                    /color-mix/i.test(raw) ||
                    !rgbNear(got, want) ||
                    Math.abs(got[3] - 1) > 0.02
                ) {
                    why.push(
                        `${tok}=${raw} (期望 ≈${want ? want.map((x) => Math.round(x)).join(",") : "?"} @ 1)`,
                    );
                }
            }

            leg(
                "theme",
                `${tc.palette}-${tc.scheme}`,
                why.length ? "FAIL" : "PASS",
                why.length
                    ? why.join("; ")
                    : `canvas=${canvasHex} accent-soft=${probe.mixed["--accent-soft"]} (${MIX_VARS.length} color-mix ok)`,
            );
        }
        leg(
            "theme",
            "errors",
            themeErrs.length ? "FAIL" : "PASS",
            themeErrs.slice(0, 3).join(" | ") || "clean",
        );
    }

    // ---------- reader 模式：阅读器容器与零溢出校验 ----------
    if (READER) {
        const route = "reader";
        const page = await browser.newPage({
            viewport: { width: 1280, height: 800 },
        });
        const errs = [];
        watchErrors(page, errs);
        let readerLoaded = true;
        try {
            await page.goto(`${BASE}/#/reader/${READER}`, {
                waitUntil: "domcontentloaded",
                timeout: 20000,
            });
            await page.waitForSelector(".pane", { timeout: 15000 });
            await page.waitForTimeout(1200);
        } catch (e) {
            leg(route, "load", "FAIL", `reader/${READER}: ${e.message}`);
            readerLoaded = false;
        }

        if (readerLoaded) {
            const viewer = await page.evaluate(() => ({
                pdfStage: document.querySelectorAll(
                    ".pdf-stage > .pdf-container > .pdfViewer",
                ).length,
                pdfPages: document.querySelectorAll(".pdfViewer .page").length,
                domBody: document.querySelectorAll(".pane-html-body").length,
                legacySlick: document.querySelectorAll(
                    ".pdfSlickContainer, .pdfSlickViewer, .pdfSlickThumbHolder",
                ).length,
                thumbsBeforeOpen:
                    document.querySelectorAll(".thumb-item").length,
            }));
            const viewerOk =
                viewer.legacySlick === 0 &&
                (viewer.pdfStage > 0 || viewer.domBody > 0);
            leg(
                route,
                "viewer",
                viewerOk ? "PASS" : "FAIL",
                `pdfStage=${viewer.pdfStage} pages=${viewer.pdfPages} dom=${viewer.domBody} legacy=${viewer.legacySlick}`,
            );

            if (viewer.pdfStage > 0) {
                const thumbBtn = page
                    .locator(".pane .pane-rail button")
                    .first();
                let thumbCount = 0;
                if (
                    viewer.thumbsBeforeOpen === 0 &&
                    (await thumbBtn.count()) > 0
                ) {
                    await thumbBtn.click();
                    await page.waitForSelector(".thumb-item canvas", {
                        timeout: 10000,
                    });
                    thumbCount = await page
                        .locator(".thumb-item canvas")
                        .count();
                    await thumbBtn.click();
                }
                leg(
                    route,
                    "thumbs",
                    viewer.thumbsBeforeOpen === 0 && thumbCount > 0
                        ? "PASS"
                        : "FAIL",
                    `before=${viewer.thumbsBeforeOpen} rendered=${thumbCount}`,
                );

                const containers = await page.locator(".pdf-container").count();
                if (containers < 2) {
                    leg(
                        route,
                        "sync",
                        "FAIL",
                        `期望 >=2 个 .pdf-container，实际 ${containers}`,
                    );
                } else {
                    const { maxA, maxB, ys } = await page.evaluate(async () => {
                        const [a, b] = [
                            ...document.querySelectorAll(".pdf-container"),
                        ];
                        const maxA = Math.max(
                            0,
                            a.scrollHeight - a.clientHeight,
                        );
                        const maxB = Math.max(
                            0,
                            b.scrollHeight - b.clientHeight,
                        );
                        const ys = [];
                        for (const frac of [0.1, 0.25, 0.4, 0.6, 0.8]) {
                            a.scrollTop = Math.round(maxA * frac);
                            await new Promise((r) => setTimeout(r, 180));
                            ys.push(b.scrollTop);
                        }
                        return { maxA, maxB, ys };
                    });
                    let mono = true;
                    for (let i = 1; i < ys.length; i++) {
                        if (ys[i] + 40 < ys[i - 1]) mono = false;
                    }
                    const scrollable = maxA > 0 && maxB > 0;
                    const progressed = ys.length >= 2 && ys.at(-1) > ys[0];
                    leg(
                        route,
                        "sync",
                        scrollable
                            ? mono && progressed
                                ? "PASS"
                                : "FAIL"
                            : "WARN",
                        `maxA=${maxA} maxB=${maxB} dstTops=[${ys.join(",")}]`,
                    );
                }

                const moreBtn = page.locator(".reader-toolbar .tb-more-btn");
                if ((await moreBtn.count()) === 0) {
                    leg(
                        route,
                        "palette",
                        "FAIL",
                        "未找到 .reader-toolbar .tb-more-btn",
                    );
                } else {
                    await moreBtn.click();
                    const appearanceRow = page.locator(
                        '.tb-menu button.tb-menu-row[aria-haspopup="dialog"]',
                    );
                    await appearanceRow.click();
                    await page.waitForSelector(".paper-dialog", {
                        timeout: 3000,
                    });
                    const sepiaOption = page.locator(
                        '.paper-dialog label.palette-option:has(input[name="paper-palette"][value="sepia"])',
                    );
                    const noneOption = page.locator(
                        '.paper-dialog label.palette-option:has(input[name="paper-palette"][value="none"])',
                    );
                    await sepiaOption.click();
                    await page.waitForTimeout(400);
                    const sepiaBg = await page.evaluate(() =>
                        getComputedStyle(document.querySelector(".pdfViewer"))
                            .getPropertyValue("--page-bg-color")
                            .trim(),
                    );
                    await noneOption.click();
                    await page.waitForTimeout(400);
                    const noneBg = await page.evaluate(() =>
                        getComputedStyle(document.querySelector(".pdfViewer"))
                            .getPropertyValue("--page-bg-color")
                            .trim(),
                    );
                    await page.keyboard.press("Escape");
                    await page.waitForTimeout(200);
                    if ((await page.locator(".paper-dialog").count()) > 0) {
                        await page
                            .locator(".paper-dialog button.btn-ghost")
                            .click();
                        await page.waitForTimeout(200);
                    }
                    const sepiaOk = rgbNear(
                        parseColor(sepiaBg),
                        parseColor("#f4ecd8"),
                        0,
                    );
                    const noneOk = rgbNear(
                        parseColor(noneBg),
                        parseColor("#ffffff"),
                        0,
                    );
                    leg(
                        route,
                        "palette",
                        sepiaOk && noneOk ? "PASS" : "FAIL",
                        `sepia=${sepiaBg} none=${noneBg}`,
                    );
                }
            }

            await page.keyboard.press("?");
            await page.waitForSelector(".kbd-help", { timeout: 3000 });
            await page.keyboard.press("Escape");
            await page.waitForTimeout(200);
            const helpLeft = await page.locator(".kbd-help").count();
            leg(
                route,
                "esc",
                helpLeft === 0 ? "PASS" : "FAIL",
                `helpLeft=${helpLeft}`,
            );

            const ov = await page.evaluate(
                () =>
                    Math.max(
                        document.documentElement.scrollWidth,
                        document.body?.scrollWidth ?? 0,
                    ) - innerWidth,
            );
            leg(
                route,
                "overflow",
                ov > 1 ? "FAIL" : "PASS",
                ov > 1 ? `1280px +${ov}` : "1280px 无横溢",
            );

            // errors 腿放在全部交互腿之后，确保捕获 thumbs/sync/palette/esc 期间的异常与 5xx
            leg(
                route,
                "errors",
                errs.length ? "FAIL" : "PASS",
                errs.slice(0, 3).join(" | ") || "clean",
            );
        }
        await page.close();
    }
} finally {
    await browser.close();
}
const extraHints = [
    READER ? null : "--reader",
    THEME ? null : "--theme",
].filter(Boolean);
console.log(
    `\n${fails ? `${fails} 条 FAIL` : "全过"}${
        extraHints.length ? `（${extraHints.join(" / ")} 可追加校验腿）` : ""
    }`,
);
process.exit(fails ? 1 : 0);
