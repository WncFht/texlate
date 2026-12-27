// @vitest-environment jsdom
// Track 1B 回归：Home auth 内联重试表单与 server 模式隐藏设置链、409 跳转 toast、
// 批量上传 i/N · 文件名进度与汇总 toast（仅全部成功清临时 key）、OptionsForm 覆盖计数徽记。

import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    health: vi.fn(),
    getSettings: vi.fn(),
    putSettings: vi.fn(),
    translate: vi.fn(),
    upload: vi.fn(),
    shareImport: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) =>
    (await import("./_homekit")).buildApiModule(
        await importOriginal<typeof import("../api/client")>(),
        mocks,
    ),
);

import { ApiError } from "../api/client";
import { t } from "../i18n";
import Home from "../pages/Home";
import { toast } from "../stores/toastStore";
import { flush, mountHome, pick, resetHomeMocks, RESP, type } from "./_homekit";

beforeEach(() => {
    resetHomeMocks(mocks);
    toast.clear();
});

describe("Track 1B Home polish regressions", () => {
    it("serverMode 401 authErr：隐藏「前往设置」链接，内联表单 Enter 直接带 Key 重试", async () => {
        mocks.health.mockResolvedValue({ ok: true, db: true, queue_depth: 0 });
        mocks.translate
            .mockRejectedValueOnce(
                new ApiError(401, "missing key", "auth_required"),
            )
            .mockResolvedValueOnce(RESP);

        const { nav, input, form } = mountHome(Home);
        await flush();
        await flush();

        type(input, "2501.14787");
        form.dispatchEvent(
            new Event("submit", { bubbles: true, cancelable: true }),
        );
        await vi.waitFor(() =>
            expect(document.body.querySelector(".auth-inline")).not.toBeNull(),
        );

        const authForm =
            document.body.querySelector<HTMLFormElement>("form.auth-inline")!;
        expect(authForm.querySelector("a")).toBeNull();
        const keyInput =
            authForm.querySelector<HTMLInputElement>(".auth-key-input")!;
        type(keyInput, "sk-retry-key");
        authForm.dispatchEvent(
            new Event("submit", { bubbles: true, cancelable: true }),
        );

        await vi.waitFor(() =>
            expect(mocks.translate).toHaveBeenCalledTimes(2),
        );
        await flush();
        expect(mocks.translate.mock.calls[1][2]).toEqual({
            apiKey: "sk-retry-key",
        });
        expect(nav).toHaveBeenCalledWith(`#/reader/${RESP.task_id}`);
    });

    it("409 duplicate_active 跳转时弹出 toast.ok 通知", async () => {
        mocks.translate.mockRejectedValueOnce(
            new ApiError(
                409,
                "active task exists",
                "duplicate_active",
                "t_aaaabbbbccccdddd",
            ),
        );
        const { nav, input, form } = mountHome(Home);
        type(input, "2501.14787");
        form.dispatchEvent(
            new Event("submit", { bubbles: true, cancelable: true }),
        );

        await vi.waitFor(() => expect(nav).toHaveBeenCalled());
        expect(
            toast.toasts().some((x) => x.text === t.home.duplicateJumped),
        ).toBe(true);
    });

    it("批量上传显示 i/N · 文件名；部分成功发 err 汇总 toast 且保留临时 Key", async () => {
        let resolveFirst!: (v: typeof RESP) => void;
        mocks.upload
            .mockImplementationOnce(
                () => new Promise<typeof RESP>((r) => (resolveFirst = r)),
            )
            .mockRejectedValueOnce(new ApiError(500, "boom-b"));

        const { key, file } = mountHome(Home);
        type(key, "sk-batch-keep");
        pick(file, [
            new File(["a"], "first.tex"),
            new File(["b"], "second.tex"),
        ]);

        await vi.waitFor(() => expect(mocks.upload).toHaveBeenCalledTimes(1));
        await flush();
        expect(document.body.querySelector(".up-label")?.textContent).toContain(
            "1/2 · first.tex",
        );

        resolveFirst(RESP);
        await vi.waitFor(() => expect(mocks.upload).toHaveBeenCalledTimes(2));
        await flush();
        await flush();

        expect(key.value).toBe("sk-batch-keep");
        expect(toast.toasts().some((x) => x.kind === "err")).toBe(true);
    });

    it("批量上传全部成功发 ok 汇总 toast 并清空临时 Key", async () => {
        mocks.upload.mockResolvedValue(RESP);
        const { key, file } = mountHome(Home);
        type(key, "sk-batch-ok");
        pick(file, [new File(["a"], "one.tex"), new File(["b"], "two.tex")]);

        await vi.waitFor(() => expect(mocks.upload).toHaveBeenCalledTimes(2));
        await flush();
        await flush();

        expect(key.value).toBe("");
        expect(toast.toasts().some((x) => x.kind === "ok")).toBe(true);
    });

    it("OptionsForm 折叠标题显示非默认覆盖项数量徽记", async () => {
        const { key } = mountHome(Home);
        const summary = () =>
            document.body.querySelector(".task-opts > summary")!;
        expect(summary().querySelector(".opts-badge")).toBeNull();

        type(key, "sk-override");
        await flush();
        expect(summary().querySelector(".opts-badge")?.textContent).toContain(
            "1",
        );

        type(key, "");
        await flush();
        expect(summary().querySelector(".opts-badge")).toBeNull();
    });
});
