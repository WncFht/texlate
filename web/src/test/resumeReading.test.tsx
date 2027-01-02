// @vitest-environment jsdom
// ResumeReading 单元测试：校验可读/已读过滤、同篇去重、倒序截断 4 篇、奇偶跨列与搜索展开隐藏。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "solid-js/web";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    openTaskEvents: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
    const { clientModuleMock } = await import("./_taskkit");
    return clientModuleMock(importOriginal, mocks);
});

import ResumeReading from "../home/ResumeReading";
import { taskStore } from "../stores/tasks";
import { snap } from "./fakes";

let dispose: (() => void) | undefined;

beforeEach(() => {
    document.body.innerHTML = "";
    mocks.tasks.mockReset().mockResolvedValue([]);
    mocks.openTaskEvents.mockReset().mockImplementation(() => ({
        closed: false,
        close: vi.fn(),
    }));
});

afterEach(() => {
    dispose?.();
    dispose = undefined;
    document.body.innerHTML = "";
    vi.restoreAllMocks();
});

const mount = (hidden = false) => {
    dispose = render(() => <ResumeReading hidden={hidden} />, document.body);
};

describe("ResumeReading", () => {
    it("无已读可读论文时保持隐藏", async () => {
        mocks.tasks.mockResolvedValueOnce([
            snap("t_unread", { status: "done", readable: true }),
            snap("t_active", {
                status: "translating",
                readable: false,
                last_read_at: 999,
            }),
        ]);
        await taskStore.refresh();
        mount();
        expect(document.querySelector(".home-resume")).toBeNull();
    });

    it("按 last_read_at 倒序去重并最多展示 4 篇，奇数篇首卡跨两列", async () => {
        mocks.tasks.mockResolvedValueOnce([
            snap("p1_old", {
                status: "done",
                readable: true,
                arxiv_id: "2501.00001v1",
                title: "Paper One Old",
                last_read_at: 100,
            }),
            snap("p1_new", {
                status: "done",
                readable: true,
                arxiv_id: "2501.00001v2",
                title: "Paper One New",
                last_read_at: 500,
            }),
            snap("p2", {
                status: "done",
                readable: true,
                arxiv_id: "2501.00002",
                title: "Paper Two",
                last_read_at: 400,
            }),
            snap("p3", {
                status: "done",
                readable: true,
                arxiv_id: "2501.00003",
                title: "Paper Three",
                last_read_at: 300,
            }),
        ]);
        await taskStore.refresh();
        mount();

        const grid = document.querySelector(".home-resume-grid")!;
        expect(grid.classList.contains("is-odd")).toBe(true);
        const cards = [
            ...document.querySelectorAll<HTMLAnchorElement>(
                ".home-resume-card",
            ),
        ];
        expect(cards.map((c) => c.getAttribute("href"))).toEqual([
            "#/reader/p1_new",
            "#/reader/p2",
            "#/reader/p3",
        ]);
    });

    it("超过 4 篇截断为最新 4 篇，偶数篇不挂 is-odd；hidden=true 时自动让位隐藏", async () => {
        mocks.tasks.mockResolvedValueOnce(
            [1, 2, 3, 4, 5].map((i) =>
                snap(`r_${i}`, {
                    status: "done",
                    readable: true,
                    arxiv_id: `2502.0000${i}`,
                    title: `Paper ${i}`,
                    last_read_at: i * 100,
                }),
            ),
        );
        await taskStore.refresh();
        mount(false);

        const grid = document.querySelector(".home-resume-grid")!;
        expect(grid.classList.contains("is-odd")).toBe(false);
        const cards = [
            ...document.querySelectorAll<HTMLAnchorElement>(
                ".home-resume-card",
            ),
        ];
        expect(cards.map((c) => c.getAttribute("href"))).toEqual([
            "#/reader/r_5",
            "#/reader/r_4",
            "#/reader/r_3",
            "#/reader/r_2",
        ]);

        dispose?.();
        dispose = undefined;
        mount(true);
        expect(document.querySelector(".home-resume")).toBeNull();
    });
});
