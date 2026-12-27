// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { createStore } from "solid-js/store";
import { render } from "solid-js/web";
import TaskProgress from "../reader/chrome/TaskProgress";
import { t } from "../i18n";
import { snap } from "./fakes";

afterEach(() => {
    vi.useRealTimers();
});

it("ETA 跳过术语等待、首批和缓存，静默后重新采样", () => {
    vi.useFakeTimers();
    const start = Date.now() / 1000;
    const message = "正在翻译正文";
    const [task, setTask] = createStore(
        snap("eta", {
            status: "translating",
            created_at: start,
            message,
        }),
    );
    const dispose = render(
        () =>
            TaskProgress({
                task,
                live: {
                    transport: "polling",
                    stages: [
                        {
                            stage: "translating",
                            at: start,
                            progress: 25,
                            message,
                        },
                    ],
                    warnings: [],
                    logs: [],
                    chunkItems: [],
                },
                title: "Demo",
                onCancel: () => {},
            }),
        document.body,
    );
    const eta = () => document.querySelector(".tp-eta")?.textContent;
    try {
        vi.advanceTimersByTime(653_000);
        expect(document.body.textContent).toContain("正在翻译正文 · 10:53");
        expect(document.body.textContent).toContain(
            t.progress.waiting.replace("{time}", "10:53"),
        );
        setTask("counters", { total: 212, done: 2, cached: 0 });
        expect(eta()).toBeUndefined();
        vi.advanceTimersByTime(5_000);
        setTask("counters", { done: 102, cached: 100 });
        expect(eta()).toBeUndefined();
        vi.advanceTimersByTime(5_000);
        setTask("counters", { done: 112 });
        expect(eta()).toBe(t.progress.etaMin.replace("{n}", "2"));
        vi.advanceTimersByTime(30_000);
        expect(eta()).toBeUndefined();
        expect(document.body.textContent).toContain(
            t.progress.waiting.replace("{time}", "0:30"),
        );
        setTask("counters", { done: 113 });
        expect(eta()).toBeUndefined();
        vi.advanceTimersByTime(5_000);
        setTask("counters", { done: 123 });
        expect(eta()).toBe(t.progress.etaUnder1);
        setTask("status", "compiling");
        expect(eta()).toBeUndefined();
    } finally {
        dispose();
    }
});
