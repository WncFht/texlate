// @vitest-environment jsdom
// Wave 2 lazy-mount 回归：单栏 translated 首开绝不挂载 original，切 split 后补挂并 keep-alive。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "solid-js/web";

const mocks = vi.hoisted(() => {
    const mounted: string[] = [];
    const disposed: string[] = [];
    const stub = (props: {
        side: string;
        onReady?(h: unknown): void;
        onDispose?(h: unknown): void;
    }) => {
        // eslint-disable-next-line solid/reactivity -- test stub reads side once
        const { side, onReady } = props;
        mounted.push(side);
        const el = document.createElement("div");
        el.dataset.mockPane = side;
        queueMicrotask(() =>
            onReady?.({
                side,
                el,
                pages: () => [],
                gotoPage: vi.fn(),
                capture: () => ({ page: 1, fraction: 0 }),
                jump: vi.fn(),
                scrollTopFor: () => 0,
            }),
        );
        return el;
    };
    return {
        mounted,
        disposed,
        stub,
        snapshot: vi.fn(),
        reader: vi.fn(),
        files: vi.fn(),
        putPosition: vi.fn(),
    };
});

vi.mock("../api/client", async (importOriginal) => {
    const mod = await importOriginal<typeof import("../api/client")>();
    return {
        ...mod,
        api: {
            ...mod.api,
            snapshot: mocks.snapshot,
            reader: mocks.reader,
            files: mocks.files,
            putPosition: mocks.putPosition,
        },
    };
});

vi.mock("../reader/panes/PdfPane", () => ({ default: mocks.stub }));

import ReaderShell from "../reader/ReaderShell";
import { clearReadingCacheForTest } from "../reader/state/readerStore";
import { resetRouterForTest } from "../router";
import { t } from "../i18n";

let dispose: (() => void) | undefined;

beforeEach(() => {
    clearReadingCacheForTest();
    mocks.mounted.length = 0;
    mocks.disposed.length = 0;
    mocks.snapshot.mockReset().mockResolvedValue({
        task_id: "t_lazy",
        kind: "arxiv",
        status: "done",
        progress: 100,
        created_at: 1_700_000_000,
        updated_at: 1_700_000_000,
    });
    mocks.reader.mockReset().mockResolvedValue({
        view: "pdf",
        alignment: { kind: "pages" },
        documents: {
            original: { version: "v-en", pages: 3, url: "/o.pdf" },
            translated: { version: "v-zh", pages: 3, url: "/z.pdf" },
        },
        reading: { mode: "translated", zoom: "page-width", sync: true },
    });
    mocks.files.mockReset().mockResolvedValue({ artifacts: {} });
    mocks.putPosition.mockReset().mockResolvedValue(undefined);
    vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue({ ok: false, json: async () => ({}) }),
    );
    window.history.replaceState({ texlateIdx: 0 }, "", "#/reader/t_lazy");
    resetRouterForTest();
});

afterEach(() => {
    dispose?.();
    dispose = undefined;
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
});

describe("ReaderShell lazy-mount 与 keep-alive", () => {
    it("reading.mode='translated' 首开只挂载 translated，切 split 补挂 original，再切回 translated 两者均 keep-alive", async () => {
        dispose = render(
            () => ReaderShell({ taskId: "t_lazy" }),
            document.body,
        );

        await vi.waitFor(() => {
            expect(mocks.mounted).toEqual(["translated"]);
        });
        expect(
            document.querySelector('[data-mock-pane="original"]'),
        ).toBeNull();
        expect(
            document.querySelector('[data-mock-pane="translated"]'),
        ).not.toBeNull();

        // 切换到双栏 → 补挂 original，translated 不重挂
        const splitBtn = [...document.querySelectorAll("button")].find(
            (b) => b.textContent?.trim() === t.reader.split,
        );
        expect(splitBtn).toBeTruthy();
        splitBtn!.click();

        await vi.waitFor(() => {
            expect(mocks.mounted).toEqual(["translated", "original"]);
        });

        // 切回单栏 translated → original keep-alive（仅 display: none）
        const zhBtn = [...document.querySelectorAll("button")].find(
            (b) => b.textContent?.trim() === t.reader.translated,
        );
        expect(zhBtn).toBeTruthy();
        zhBtn!.click();
        expect(mocks.mounted).toEqual(["translated", "original"]);
        const origSlot = document
            .querySelector('[data-mock-pane="original"]')
            ?.closest(".pane-slot") as HTMLElement | null;
        expect(origSlot?.style.display).toBe("none");
    });
});
