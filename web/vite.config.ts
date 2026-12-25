import { defineConfig, type Plugin } from "vitest/config";
import solid from "vite-plugin-solid";
import {
    cpSync,
    createReadStream,
    existsSync,
    readdirSync,
    readFileSync,
    statSync,
    writeFileSync,
} from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { Connect } from "vite";

const require = createRequire(import.meta.url);
const rootDir = path.dirname(fileURLToPath(import.meta.url));
const pdfjsDir = path.dirname(require.resolve("pdfjs-dist/package.json"));

function pdfjsAssetsMiddleware(dir: string): Connect.NextHandleFunction {
    return (req, res, next) => {
        const mm = req.url?.match(
            /^\/pdfjs\/(cmaps|standard_fonts|wasm)\/(.+)$/,
        );
        if (!mm) return next();
        const file = path.join(dir, mm[1], path.basename(mm[2]));
        if (!existsSync(file) || !statSync(file).isFile()) {
            res.writeHead(404);
            res.end();
            return;
        }
        res.writeHead(200, { "content-type": "application/octet-stream" });
        createReadStream(file).pipe(res);
    };
}

/** build 收尾：pdfjs 静态资源进 dist/pdfjs/ + 依赖许可证汇总 */
function pdfjsAssetsPlugin(): Plugin {
    return {
        name: "texlate-pdfjs-assets",
        apply: "build",
        closeBundle() {
            const out = path.join(rootDir, "dist/pdfjs");
            for (const dir of ["cmaps", "standard_fonts", "wasm"]) {
                cpSync(path.join(pdfjsDir, dir), path.join(out, dir), {
                    recursive: true,
                });
            }
            writeFileSync(
                path.join(rootDir, "dist/THIRD_PARTY_LICENSES.txt"),
                collectLicenses(),
            );
        },
    };
}

function collectLicenses(): string {
    const pkg = JSON.parse(
        readFileSync(path.join(rootDir, "package.json"), "utf8"),
    ) as {
        dependencies?: Record<string, string>;
    };
    let out =
        "TeXlate Web — Third-Party Licenses\n==================================\n";
    for (const name of new Set(Object.keys(pkg.dependencies ?? {}))) {
        try {
            const dir = path.dirname(require.resolve(`${name}/package.json`));
            const meta = JSON.parse(
                readFileSync(path.join(dir, "package.json"), "utf8"),
            ) as {
                version: string;
                license?: string;
            };
            const licFile = readdirSync(dir).find((f) =>
                /^licen[sc]e/i.test(f),
            );
            out += `\n## ${name}@${meta.version} — ${meta.license ?? "unknown"}\n\n`;
            if (licFile)
                out +=
                    readFileSync(path.join(dir, licFile), "utf8").trim() + "\n";
        } catch {
            /* 解析不到就跳过该依赖 */
        }
    }
    return out;
}

function pdfjsDevAssets(): Plugin {
    return {
        name: "texlate-pdfjs-dev-assets",
        apply: "serve",
        configureServer(server) {
            server.middlewares.use(pdfjsAssetsMiddleware(pdfjsDir));
        },
    };
}

/**
 * @pdfslick/core 的 dist 在模块顶层写了
 * `workerSrc = new URL('pdfjs-dist/build/pdf.worker.min.mjs', import.meta.url)`——
 * 指向其 vendored 副本，build 时被静态分析产出第二份 ~1.26MB worker 资产。
 * （Wave 2B 移除 @pdfslick/solid 时一并删除本插件。）
 */
function pdfslickWorkerDedup(): Plugin {
    const WORKER_URL =
        /new URL\(['"]pdfjs-dist\/build\/pdf\.worker\.min\.mjs['"],\s*import\.meta\.url\)\.toString\(\)/;
    return {
        name: "texlate-pdfslick-worker-dedup",
        transform(code, id) {
            if (!id.includes("@pdfslick") || !WORKER_URL.test(code))
                return null;
            return { code: code.replace(WORKER_URL, '""'), map: null };
        },
    };
}

/** KaTeX 字体只留 woff2（es2022 现代浏览器命中即停，ttf/woff 从未被请求） */
function katexWoff2Only(): Plugin {
    return {
        name: "texlate-katex-woff2-only",
        apply: "build",
        generateBundle(_opts, bundle) {
            for (const key of Object.keys(bundle)) {
                if (/KaTeX_.*\.(?:ttf|woff)$/.test(key)) delete bundle[key];
            }
        },
    };
}

const API_TARGET = process.env.VITE_API_TARGET ?? "http://127.0.0.1:8765";

export default defineConfig({
    plugins: [
        solid(),
        pdfjsDevAssets(),
        pdfslickWorkerDedup(),
        katexWoff2Only(),
        pdfjsAssetsPlugin(),
    ],
    server: {
        port: 5199,
        strictPort: true,
        proxy: {
            "/api": {
                target: API_TARGET,
                changeOrigin: true,
                configure(proxy) {
                    proxy.on("proxyReq", (req) => {
                        req.setHeader("origin", API_TARGET);
                    });
                },
            },
        },
    },
    build: {
        target: "es2022",
        chunkSizeWarningLimit: 1100,
    },
    test: {
        environment: "node",
        include: ["src/**/*.test.ts"],
    },
});
