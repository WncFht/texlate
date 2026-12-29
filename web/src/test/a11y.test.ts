// @vitest-environment jsdom
// a11y 散点回归：TaskList 行进度条 role=progressbar 带任务名 aria-label。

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
import TaskList from "../components/TaskList";
import type { TaskSnapshot } from "../api/client";
import { resetHomeMocks } from "./_homekit";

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

describe("TaskList 进度条 a11y", () => {
    it(".task-bar 有 role=progressbar + 任务名 aria-label", () => {
        const task: TaskSnapshot = {
            task_id: "t_aa",
            kind: "arxiv",
            status: "translating",
            progress: 36,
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
        dispose = render(() => TaskList({ tasks: [task] }), document.body);
        const bar = document.body.querySelector(".task-bar");
        expect(bar?.getAttribute("role")).toBe("progressbar");
        expect(bar?.getAttribute("aria-label")).toBe("My Paper");
        expect(bar?.getAttribute("aria-valuenow")).toBe("36");
    });
});
