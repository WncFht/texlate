// @vitest-environment jsdom
import { createSignal } from "solid-js";
import { render } from "solid-js/web";
import { afterEach, expect, it, vi } from "vitest";
import { fmt, t } from "../i18n";
import { PdfSidebar } from "../reader/panes/PdfChrome";
import type { PdfSession } from "../reader/pdf/pdfSession";

let dispose: () => void;
afterEach(() => {
    dispose();
    vi.restoreAllMocks();
    localStorage.clear();
});

function mount(url: string) {
    const [pageNumber, setPage] = createSignal(12);
    const gotoPage = vi.fn((n: number) => setPage(n));
    const session = {
        url,
        pageNumber,
        gotoPage,
        loaded: () => true,
        annotationEditorMode: () => 0,
        hasAnnot: () => false,
    } as unknown as PdfSession;
    dispose = render(
        () => (
            <PdfSidebar
                session={() => session}
                onOpenFind={() => {}}
                onToggleInfo={() => {}}
            />
        ),
        document.body,
    );
    const open = () =>
        document
            .querySelector<HTMLButtonElement>(
                `.rail-btn[aria-label="${t.pane.bookmarks}"]`,
            )!
            .click();
    const toggle = () =>
        document.querySelector<HTMLButtonElement>(".bookmark-toggle")!.click();
    const rows = () => [
        ...document.querySelectorAll<HTMLButtonElement>(
            ".side-bookmarks li button",
        ),
    ];
    return { open, toggle, rows, setPage, gotoPage };
}

const translated = "/api/files/t_1/zh.pdf?version=1";

it("只在打开书签时读取，重开后按页码列出并支持跳转和取消", () => {
    const read = vi.spyOn(Storage.prototype, "getItem");
    const first = mount(translated);
    expect(read).not.toHaveBeenCalledWith(expect.stringContaining(translated));
    first.open();
    expect(read).toHaveBeenCalledWith(expect.stringContaining(translated));
    first.toggle();
    first.setPage(3);
    first.toggle();
    dispose();
    const second = mount(translated);
    second.open();
    expect(second.rows().map((item) => item.textContent)).toEqual(
        [3, 12].map((n) => fmt(t.pane.bookmarkPage, { n })),
    );
    second.rows()[0].click();
    expect(second.gotoPage).toHaveBeenCalledWith(3);
    expect(second.rows()[0].getAttribute("aria-current")).toBe("page");
    second.toggle();
    dispose();
    const third = mount(translated);
    third.open();
    expect(third.rows()).toHaveLength(1);
    expect(third.rows()[0].textContent).toBe(
        fmt(t.pane.bookmarkPage, { n: 12 }),
    );
});

it("原文、其他任务与重新编译的译文不沿用旧页码", () => {
    const initial = mount(translated);
    initial.open();
    initial.toggle();
    for (const url of [
        "/api/files/t_1/en.pdf?version=1",
        "/api/files/t_2/zh.pdf?version=1",
        "/api/files/t_1/zh.pdf?version=2",
    ]) {
        dispose();
        const other = mount(url);
        other.open();
        expect(other.rows()).toHaveLength(0);
    }
});

it("浏览器拒绝存储时提示失败，不显示未保存的页码", () => {
    const panel = mount(translated);
    panel.open();
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
        throw new DOMException("Quota exceeded");
    });
    panel.toggle();
    expect(panel.rows()).toHaveLength(0);
    expect(document.querySelector('[role="alert"]')?.textContent).toBe(
        t.pane.bookmarkError,
    );
});
