// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    getChannels: vi.fn(),
    setChannelRoute: vi.fn(),
    arxivVersions: vi.fn(),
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

import { render } from "solid-js/web";
import { t } from "../i18n";
import Home from "../pages/Home";
import Toolbar from "../reader/chrome/Toolbar";
import { settingsStore } from "../stores/settings";
import { taskStore } from "../stores/tasks";
import { flush, mountHome, pick, resetHomeMocks, type } from "./_homekit";

const task = {
    task_id: "t_1",
    arxiv_id: "2501.14787v2",
    status: "done",
    kind: "arxiv",
    model: "flash",
    title: "Test Paper",
    created_at: 1700000000,
    readable: true,
};
beforeEach(async () => {
    resetHomeMocks(mocks);
    mocks.tasks.mockResolvedValue([
        task,
        {
            ...task,
            task_id: "t_2",
            model: "hy",
            status: "partial",
            created_at: 1700100000,
        },
        { ...task, task_id: "t_3", readable: false },
        { ...task, task_id: "t_4", arxiv_id: "2501.14788" },
    ]);
    mocks.getChannels.mockResolvedValue({
        active_id: "one",
        active_model: "flash",
        channels: [
            {
                id: "one",
                name: "Astra",
                enabled: true,
                has_api_key: true,
                models: [{ model: "flash", reasoning_effort: "medium" }],
            },
            {
                id: "two",
                name: "Local",
                enabled: true,
                has_env_key: true,
                models: [
                    { model: "alias", redirect_model: "hy" },
                    { model: "disabled", enabled: false },
                ],
            },
            {
                id: "off",
                enabled: false,
                has_api_key: true,
                models: [{ model: "hidden" }],
            },
        ],
    });
    await Promise.all([taskStore.refresh(), settingsStore.refresh()]);
});

function chooseLocal() {
    const select = document.querySelector<HTMLSelectElement>("#home-model")!;
    expect(select.options[0].textContent).toContain("flash · medium · Astra");
    expect(select.options).toHaveLength(4);
    select.selectedIndex = 2;
    select.dispatchEvent(new Event("change", { bubbles: true }));
    expect(select.selectedOptions[0].textContent).toContain("hy · Local");
    return select;
}

describe("Home version selection", () => {
    it("opens readable versions by canonical paper ID without a submission", () => {
        const { input, form, nav } = mountHome(Home);
        type(input, "https://arxiv.org/pdf/2501.14787v1.pdf");
        const links =
            document.querySelectorAll<HTMLAnchorElement>(".version-list a");
        expect(links).toHaveLength(2);
        expect(links[0].getAttribute("href")).toBe("#/reader/t_2");
        form.dispatchEvent(
            new Event("submit", { bubbles: true, cancelable: true }),
        );
        links[1].click();
        expect(nav.mock.calls[0][0]).toBe("#/reader/t_1");
        expect(mocks.translate).not.toHaveBeenCalled();
    });

    it("requires explicit fresh consent per ID and sends only the selected channel and wire model", () => {
        const { input, form } = mountHome(Home);
        type(input, "2501.14787");
        chooseLocal();
        const box = () =>
            document.querySelector<HTMLInputElement>(".home-versions input")!;
        box().click();
        type(input, "2501.14788");
        expect(box().checked).toBe(false);
        box().click();
        expect(mocks.translate).not.toHaveBeenCalled();
        form.requestSubmit();
        expect(mocks.translate).toHaveBeenCalledWith(
            "2501.14788",
            expect.objectContaining({
                model: "hy",
                options: expect.objectContaining({
                    prefer: "fresh",
                    channel_id: "two",
                }),
            }),
            undefined,
        );
        expect(mocks.setChannelRoute).not.toHaveBeenCalled();
    });

    it("keeps explicit reuse available when the library has a match", () => {
        const { input, form } = mountHome(Home);
        type(input, "2501.14787");
        const reuse = [
            ...document.querySelectorAll<HTMLButtonElement>(".opts-adv button"),
        ].find((button) => button.textContent === t.home.preferReuse)!;
        reuse.click();
        form.requestSubmit();
        expect(mocks.translate.mock.calls[0][1].options.prefer).toBe("reuse");
    });

    it("never sends a selected channel to the self-contained share importer", () => {
        const { file } = mountHome(Home);
        chooseLocal();
        pick(file, new File(["text"], "paper.share.zip"));
        expect(mocks.shareImport.mock.calls[0][1].channel_id).toBeUndefined();
    });

    it("requires a nonempty manual model for uploads", () => {
        const { file } = mountHome(Home);
        const select = chooseLocal();
        select.value = "custom";
        select.dispatchEvent(new Event("change", { bubbles: true }));
        const f = new File(["text"], "paper.tex");
        pick(file, f);
        expect(mocks.upload).not.toHaveBeenCalled();
        type(
            document.querySelector<HTMLInputElement>(".home-pickers input")!,
            "custom-model",
        );
        pick(file, f);
        const fields = mocks.upload.mock.calls[0][1];
        expect(fields.model).toBe("custom-model");
        expect(fields.options.channel_id).toBeUndefined();
    });

    it("sends a channel selection on file upload", () => {
        const { file } = mountHome(Home);
        chooseLocal();
        pick(file, new File(["text"], "paper.tex"));
        expect(mocks.upload.mock.calls[0][1]).toMatchObject({
            model: "hy",
            options: { channel_id: "two" },
        });
    });

    it("dropping the channel for a temporary key also clears the previous model", () => {
        const { key, input, form } = mountHome(Home);
        const select = chooseLocal();
        type(key, "temp");
        expect(select.value).toBe("");
        type(input, "2501.14789");
        form.requestSubmit();
        const [, body, byok] = mocks.translate.mock.calls[0];
        expect(byok).toEqual({ apiKey: "temp" });
        expect(body.model).toBeUndefined();
        expect(body.options.channel_id).toBeUndefined();
    });

    it("fetches arXiv versions, pre-selects pinned vN, and submits the chosen version with source", async () => {
        mocks.arxivVersions.mockResolvedValue({
            arxiv_id: "2501.14789",
            latest: 2,
            versions: ["v1", "v2"],
        });
        const { input, form } = mountHome(Home);
        type(input, "2501.14789v1");
        await vi.waitFor(() =>
            expect(mocks.arxivVersions).toHaveBeenCalledWith(
                "2501.14789",
                expect.any(AbortSignal),
            ),
        );
        const select =
            document.querySelector<HTMLSelectElement>("#home-version")!;
        expect(select).not.toBeNull();
        expect([...select.options].map((o) => o.value)).toEqual([
            "",
            "v2",
            "v1",
        ]);
        expect(select.value).toBe("v1");

        // Switch to html source channel and submit v1
        const htmlBtn = [
            ...document.querySelectorAll<HTMLButtonElement>(".opts-adv button"),
        ].find((b) => b.textContent === t.home.srcHtml)!;
        htmlBtn.click();
        form.requestSubmit();
        await vi.waitFor(() =>
            expect(mocks.translate).toHaveBeenCalledTimes(1),
        );
        await flush();
        expect(mocks.translate).toHaveBeenLastCalledWith(
            "2501.14789v1",
            expect.objectContaining({
                options: expect.objectContaining({ source: "html" }),
            }),
            undefined,
        );

        // Switch to latest ("") — submits base ID without refetching versions
        select.value = "";
        select.dispatchEvent(new Event("change", { bubbles: true }));
        form.requestSubmit();
        await vi.waitFor(() =>
            expect(mocks.translate).toHaveBeenCalledTimes(2),
        );
        expect(mocks.translate).toHaveBeenLastCalledWith(
            "2501.14789",
            expect.objectContaining({
                options: expect.objectContaining({ source: "html" }),
            }),
            undefined,
        );
        expect(mocks.arxivVersions).toHaveBeenCalledTimes(1);
    });

    it("keeps version selector hidden on single version or API failure", async () => {
        mocks.arxivVersions.mockRejectedValueOnce(new Error("offline"));
        const { input, form } = mountHome(Home);
        type(input, "2501.14790");
        await vi.waitFor(() =>
            expect(mocks.arxivVersions).toHaveBeenCalledWith(
                "2501.14790",
                expect.any(AbortSignal),
            ),
        );
        expect(document.querySelector("#home-version")).toBeNull();
        form.requestSubmit();
        expect(mocks.translate).toHaveBeenCalledWith(
            "2501.14790",
            expect.anything(),
            undefined,
        );

        mocks.arxivVersions.mockResolvedValueOnce({
            arxiv_id: "2501.14791",
            latest: 1,
            versions: ["v1"],
        });
        type(input, "2501.14791");
        await vi.waitFor(() =>
            expect(mocks.arxivVersions).toHaveBeenCalledWith(
                "2501.14791",
                expect.any(AbortSignal),
            ),
        );
        expect(document.querySelector("#home-version")).toBeNull();
    });

    it("keeps fresh opt-in active when switching v* on the same paper", async () => {
        mocks.tasks.mockResolvedValue([
            {
                ...task,
                task_id: "t_exist",
                arxiv_id: "2501.14789v1",
                status: "done",
                readable: true,
            },
        ]);
        await taskStore.refresh();
        mocks.arxivVersions.mockResolvedValue({
            arxiv_id: "2501.14789",
            latest: 2,
            versions: ["v1", "v2"],
        });
        const { input, form } = mountHome(Home);
        type(input, "2501.14789");
        await vi.waitFor(() =>
            expect(mocks.arxivVersions).toHaveBeenCalledWith(
                "2501.14789",
                expect.any(AbortSignal),
            ),
        );
        const checkbox = document.querySelector<HTMLInputElement>(
            '.home-versions input[type="checkbox"]',
        )!;
        checkbox.click();
        await flush();
        expect(checkbox.checked).toBe(true);

        const select =
            document.querySelector<HTMLSelectElement>("#home-version")!;
        select.value = "v2";
        select.dispatchEvent(new Event("change", { bubbles: true }));
        await flush();
        expect(checkbox.checked).toBe(true);
        const submit = form.querySelector<HTMLButtonElement>(
            'button[type="submit"]',
        )!;
        expect(submit.disabled).toBe(false);
    });

    it("renders v* edition labels in Toolbar switcher and Home Versions list", async () => {
        mocks.tasks.mockResolvedValue([
            {
                ...task,
                task_id: "t_v1",
                arxiv_id: "2501.14787v1",
                model: "deepseek-v4.1-flash",
                published_engine: "hjfy-pdflatex",
                target_lang: "zh-CN",
                created_at: 1700000000,
            },
            {
                ...task,
                task_id: "t_v2",
                kind: "arxiv_html",
                arxiv_id: "2501.14787v2",
                model: "hy-mt3-1.8b",
                published_engine: "html",
                target_lang: "zh-CN",
                status: "partial",
                created_at: 1700100000,
            },
        ]);
        await taskStore.refresh();

        const dispose = render(
            () =>
                Toolbar({
                    title: "Test Paper",
                    mode: "split",
                    syncing: true,
                    zoom: "100%",
                    page: 1,
                    numPages: 5,
                    downloads: [],
                    arxivId: "2501.14787v2",
                    taskId: "t_v2",
                    onMode: () => {},
                    onSync: () => {},
                    onZoom: () => {},
                    onGotoPage: () => {},
                    onSwap: () => {},
                    onRetry: () => {},
                    onCancel: () => {},
                }),
            document.body,
        );
        try {
            const opts = [
                ...document.querySelectorAll<HTMLOptionElement>(
                    ".tb-editions option",
                ),
            ];
            expect(opts.map((o) => o.textContent)).toEqual([
                `v2 · hy-mt3-1.8b · HTML · ${t.home.partialRead}`,
                "v1 · deepseek-v4.1-flash",
            ]);
            expect(opts[0].selected).toBe(true);
        } finally {
            dispose();
        }
    });
});
