// @vitest-environment jsdom
// Reader 缩放持久化落地回归：reading.zoom 恢复后必须直传 PdfPane.scaleValue
// 与 HtmlPane.zoom（Wave 2 起由各窗格本地拥有缩放，不再经 navController 副作用下推）。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => {
    const receivedScaleValue: Record<string, string[]> = {};
    const receivedZoom: Record<string, string[]> = {};
    const base = (side: string) => ({
        side,
        el: document.createElement("div"),
        pages: () => [] as { page: number; top: number; height: number }[],
        gotoPage: vi.fn(),
        capture: vi.fn(),
        jump: vi.fn(),
        scrollTopFor: () => null as number | null,
        openFind: vi.fn(),
    });
    const stub =
        (kind: "pdf" | "html") =>
        (props: {
            side: string;
            scaleValue?: string;
            zoom?: string;
            onReady?(h: unknown): void;
        }) => {
            // eslint-disable-next-line solid/reactivity -- 测试桩同步读 props，无需追踪
            const { side, onReady } = props;
            const h = base(side);
            if (kind === "pdf") {
                (receivedScaleValue[side] ??= []).push(props.scaleValue ?? "");
            } else {
                (receivedZoom[side] ??= []).push(props.zoom ?? "");
            }
            queueMicrotask(() => onReady?.(h));
            return h.el;
        };
    return {
        snapshot: vi.fn(),
        reader: vi.fn(),
        files: vi.fn(),
        putPosition: vi.fn(),
        receivedScaleValue,
        receivedZoom,
        pdfStub: stub("pdf"),
        htmlStub: stub("html"),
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

vi.mock("../reader/panes/PdfPane", () => ({ default: mocks.pdfStub }));
vi.mock("../reader/panes/HtmlPane", () => ({ default: mocks.htmlStub }));

import { render } from "solid-js/web";
import Reader from "../pages/Reader";
import { clearReadingCacheForTest } from "../reader/state/readerStore";

let dispose: (() => void) | undefined;

const SNAP = {
    task_id: "t_zoom",
    kind: "arxiv",
    status: "done",
    progress: 100,
    created_at: 1_700_000_000,
    updated_at: 1_700_000_000,
};

const INFO = {
    view: "pdf",
    documents: {
        original: { version: "v-en", pages: 3, url: "/o.pdf" },
        translated: { version: "v-zh", pages: 3, url: "/z.pdf" },
    },
    reading: { mode: "split", zoom: "150%", sync: true },
};

beforeEach(() => {
    clearReadingCacheForTest();
    mocks.snapshot.mockReset().mockResolvedValue(SNAP);
    mocks.reader.mockReset().mockResolvedValue(INFO);
    mocks.files.mockReset().mockResolvedValue({ artifacts: {} });
    mocks.putPosition.mockReset().mockResolvedValue(undefined);
    for (const k of Object.keys(mocks.receivedScaleValue))
        delete mocks.receivedScaleValue[k];
    for (const k of Object.keys(mocks.receivedZoom))
        delete mocks.receivedZoom[k];
    vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue({ ok: false, json: async () => ({}) }),
    );
});

afterEach(() => {
    dispose?.();
    dispose = undefined;
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
});

describe("Reader 缩放恢复落地", () => {
    it("reading.zoom=150% → 两侧 PdfPane 挂载即收 scaleValue='150%'", async () => {
        dispose = render(() => Reader({ taskId: "t_zoom" }), document.body);

        await vi.waitFor(() => {
            expect(mocks.receivedScaleValue.original).toContain("150%");
            expect(mocks.receivedScaleValue.translated).toContain("150%");
        });
    });

    it("命名缩放值 → PdfPane.scaleValue 直传 page-fit", async () => {
        mocks.reader.mockResolvedValue({
            ...INFO,
            reading: { mode: "split", zoom: "page-fit", sync: true },
        });
        dispose = render(() => Reader({ taskId: "t_zoom" }), document.body);

        await vi.waitFor(() => {
            expect(mocks.receivedScaleValue.original).toContain("page-fit");
            expect(mocks.receivedScaleValue.translated).toContain("page-fit");
        });
    });

    it("view=html → 缩放直传 HtmlPane.zoom", async () => {
        mocks.reader.mockResolvedValue({ ...INFO, view: "html" });
        vi.stubGlobal(
            "fetch",
            vi.fn().mockResolvedValue({
                ok: true,
                json: async () => ({
                    version: 2,
                    documents: {},
                    chunks: [{ seq: 0, en: "a", zh: "甲" }],
                }),
            }),
        );
        dispose = render(() => Reader({ taskId: "t_zoom" }), document.body);

        await vi.waitFor(() => {
            expect(mocks.receivedZoom.original).toContain("150%");
            expect(mocks.receivedZoom.translated).toContain("150%");
        });
        expect(mocks.receivedScaleValue.original).toBeUndefined();
    });
});
