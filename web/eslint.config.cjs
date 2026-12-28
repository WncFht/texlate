// web/ 独立 ESM 工程的 eslint flat config。刻意用 .cjs：仓库根 eslint
// 把一切 *.{js,mjs,cjs} 当 CommonJS lint，本文件必须能被根链解析。
const js = require("@eslint/js");
const globals = require("globals");
const tseslint = require("typescript-eslint");
const solid = require("eslint-plugin-solid");

const API_INTERNAL_PATTERNS = [
    {
        group: [
            "./api/types",
            "./api/rest",
            "./api/sse",
            "./api/idem",
            "./api/schema.gen",
            "./api/enums.gen",
            "../api/types",
            "../api/rest",
            "../api/sse",
            "../api/idem",
            "../api/schema.gen",
            "../api/enums.gen",
            "**/api/types",
            "**/api/rest",
            "**/api/sse",
            "**/api/idem",
            "**/api/schema.gen",
            "**/api/enums.gen",
        ],
        message: "Import from api/client facade instead of api internals.",
    },
];

const READER_BOUNDARY_PATTERNS = [
    {
        group: ["./reader/*", "../reader/*", "**/reader/**"],
        message:
            "Shell modules must not import src/reader/** (only pages/Reader.tsx and src/reader/** may).",
    },
];

const HIGH_SIGNAL_RULES = {
    eqeqeq: ["error", "smart"],
    "array-callback-return": "error",
    "default-case-last": "error",
    "no-alert": "error",
    "no-constructor-return": "error",
    "no-else-return": "error",
    "no-eval": "error",
    "no-implied-eval": "error",
    "no-return-assign": "error",
    "no-self-compare": "error",
    "no-sequences": "error",
    "no-template-curly-in-string": "error",
    "no-throw-literal": "error",
    "no-unmodified-loop-condition": "error",
    "no-unneeded-ternary": "error",
    "no-unreachable-loop": "error",
    "no-useless-rename": "error",
    "object-shorthand": "error",
};

module.exports = tseslint.config(
    {
        ignores: [
            "dist/",
            "node_modules/",
            "scripts/",
            "tmp/",
            "src/api/*.gen.ts",
        ],
    },
    js.configs.recommended,
    ...tseslint.configs.recommended,
    {
        // 本文件自身：CJS 配置脚本，能被根链与本链同时解析
        files: ["**/*.cjs"],
        languageOptions: {
            sourceType: "commonjs",
            globals: { ...globals.node },
        },
        rules: {
            "@typescript-eslint/no-require-imports": "off",
        },
    },
    {
        // 纯浏览器源码（无 Node 全局）
        files: ["src/**/*.{ts,tsx}"],
        ignores: ["src/test/**"],
        languageOptions: {
            globals: { ...globals.browser },
        },
        rules: {
            "@typescript-eslint/no-unused-vars": [
                "error",
                { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
            ],
            ...HIGH_SIGNAL_RULES,
        },
    },
    {
        // Node 环境（vite 配置与 vitest 测试）
        files: ["vite.config.ts", "src/test/**/*.{ts,tsx}"],
        languageOptions: {
            globals: { ...globals.browser, ...globals.node },
        },
        rules: {
            "@typescript-eslint/no-unused-vars": [
                "error",
                { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
            ],
            "@typescript-eslint/no-non-null-assertion": "off",
            "@typescript-eslint/no-explicit-any": "off",
            ...HIGH_SIGNAL_RULES,
        },
    },
    {
        files: ["src/**/*.{ts,tsx}"],
        ...solid.configs["flat/typescript"],
    },
    {
        // API 单入口门禁：非 api/** 代码只能从 api/client 导入
        files: ["src/**/*.{ts,tsx}"],
        ignores: ["src/api/**"],
        rules: {
            "no-restricted-imports": [
                "error",
                { patterns: API_INTERNAL_PATTERNS },
            ],
        },
    },
    {
        // Shell → Reader 边界门禁 + API 单入口门禁（合并在同配置对象避免覆盖）
        files: ["src/**/*.{ts,tsx}"],
        ignores: [
            "src/api/**",
            "src/reader/**",
            "src/pages/Reader.tsx",
            "src/test/**",
        ],
        rules: {
            "no-restricted-imports": [
                "error",
                {
                    patterns: [
                        ...API_INTERNAL_PATTERNS,
                        ...READER_BOUNDARY_PATTERNS,
                    ],
                },
            ],
        },
    },
);
