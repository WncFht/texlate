// @vitest-environment jsdom
// a11y 散点回归：DocInfo 弹层 Escape 关闭；TaskList 行进度条
// role=progressbar 带任务名 aria-label。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    files: vi.fn(),
    deleteTask: vi.fn(),
}));

// vi.mock 提升限制——工厂体内再引 _homekit（顶层 import 进不了 hoisted 作用域）
vi.mock("../api/client", async (importOriginal) =>
    (await import("./_homekit")).buildApiModule(
        await importOriginal<typeof import("../api/client")>(),
        mocks,
    ),
);

import { render } from "solid-js/web";
import { DocInfo } from "../reader/panes/PdfChrome";
import TaskList from "../components/TaskList";
import type { TaskSnapshot } from "../api/client";
import { flush, resetHomeMocks } from "./_homekit";

// 本文件直挂 DocInfo/TaskList（非经 mountHome）——dispose/afterEach 仍自留；
// _homekit 顶层 afterEach 只摘 mountHome 的件并清 body，与本件互补
let dispose: (() => void) | undefined;

beforeEach(() => {
    resetHomeMocks(mocks);
    mocks.files.mockResolvedValue({ artifacts: {} });
    mocks.deleteTask.mockResolvedValue(undefined);
});

afterEach(() => {
    dispose?.();
    dispose = undefined;
    document.body.innerHTML = "";
});

describe("DocInfo 文档信息弹层", () => {
    const meta = { filename: "a.pdf", title: "Demo Paper" };

    it("渲染 dialog 与文档元数据，点击关闭钮触发 onClose（Esc 由统一 EscStack 托管）", async () => {
        const onClose = vi.fn();
        dispose = render(
            () => DocInfo({ meta, numPages: 5, onClose }),
            document.body,
        );
        await flush();
        expect(document.body.querySelector("[role='dialog']")).not.toBeNull();
        expect(document.body.textContent).toContain("a.pdf");
        expect(document.body.textContent).toContain("5");
        // 不挂独立 document Escape 监听（Esc 归全局 EscStack）
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
        expect(onClose).not.toHaveBeenCalled();
        document.body.querySelector<HTMLButtonElement>(".docinfo .fb-btn")?.click();
        expect(onClose).toHaveBeenCalledTimes(1);
    });
});

describe("TaskList 进度条 a11y", () => {
    it(".task-bar 有 role=progressbar + 任务名 aria-label", () => {
        const task: TaskSnapshot = {
            task_id: "t_aa",
            kind: "arxiv",
            status: "done",
            progress: 100,
            message: "",
            counters: {},
            error: null,
            artifacts: {},
            warnings: [],
            published_rev: 1,
            last_seq: 0,
            title: "My Paper",
            created_at: 1_700_000_000,
            updated_at: 1_700_000_000,
        };
        dispose = render(
            () => TaskList({ tasks: [task], onOpen: vi.fn() }),
            document.body,
        );
        const bar = document.body.querySelector(".task-bar");
        expect(bar?.getAttribute("role")).toBe("progressbar");
        expect(bar?.getAttribute("aria-label")).toBe("My Paper");
        expect(bar?.getAttribute("aria-valuenow")).toBe("100");
    });
});
