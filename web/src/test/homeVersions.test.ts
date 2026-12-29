// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    tasks: vi.fn(),
    getChannels: vi.fn(),
    setChannelRoute: vi.fn(),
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

import { t } from "../i18n";
import Home from "../pages/Home";
import { settingsStore } from "../stores/settings";
import { taskStore } from "../stores/tasks";
import { mountHome, pick, resetHomeMocks, type } from "./_homekit";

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
    it("按阅读时间打开原来的译本，跳过不可读记录，输入论文时隐藏续读入口", () => {
        const { input, nav } = mountHome(Home);
        const resume = () =>
            document.querySelector<HTMLAnchorElement>(".home-resume");
        expect(resume()).toBeNull();
        taskStore.patch("t_3", { last_read_at: 300 });
        expect(resume()).toBeNull();
        taskStore.patch("t_2", { last_read_at: 100 });
        expect(resume()?.getAttribute("href")).toBe("#/reader/t_2");
        taskStore.patch("t_1", { last_read_at: 200 });
        expect(resume()?.textContent).toContain(task.title);
        type(input, "2501.14788");
        expect(resume()).toBeNull();
        type(input, "");
        resume()!.click();
        expect(nav.mock.calls[0][0]).toBe("#/reader/t_1");
        expect(mocks.translate).not.toHaveBeenCalled();
    });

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
});
