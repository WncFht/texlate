// @vitest-environment jsdom
import { createSignal } from "solid-js";
import { afterEach, expect, it, vi } from "vitest";
import type { Channel, ProbeReport } from "../api/client";
import ChannelDrawer from "../channels/ChannelDrawer";
import { blankDraft, blankModel, draftOf, type Draft } from "../channels/model";
import { t } from "../i18n";
import { settingsStore } from "../stores/settings";
import { flush } from "./_taskkit";
import { mountToBody } from "./helpers";

const report: ProbeReport = {
    at: "now",
    models: { alpha: { verdict: "usable" } },
};
const channel: Channel = {
    ...blankDraft(),
    id: "a",
    name: "A",
    base_url: "https://example.org/v1",
    has_api_key: true,
    has_env_key: false,
    models: [{ ...blankModel(), model: "alpha" }],
};
const get = (selector: string) =>
    document.querySelector<HTMLButtonElement>(selector)!;
const type = (selector: string, value: string) => {
    const input = document.querySelector<HTMLInputElement>(selector)!;
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
};
const save = ".ch-drawer-foot .btn-primary";
const testButton = ".ch-rowops .ch-op";
const badge = ".ch-mtable .ch-badge";
function mount(initial = draftOf(channel), saved = channel) {
    const [draft, setDraft] = createSignal(initial);
    const update = (patch: Partial<Draft>) =>
        setDraft((d) => ({ ...d, ...patch }));
    const byId = vi
        .spyOn(settingsStore, "probeChannel")
        .mockResolvedValue(report);
    const bare = vi
        .spyOn(settingsStore, "probeChannelBare")
        .mockResolvedValue(report);
    const onReport = vi.fn();
    const onSave = vi.fn();
    mountToBody(() => (
        <ChannelDrawer
            draft={draft()}
            channels={[saved]}
            presets={[]}
            busy={false}
            initialSection={initial.id ? "models" : "basic"}
            reportOf={() => report}
            onReport={onReport}
            onUpdate={update}
            onSave={onSave}
            onClose={vi.fn()}
            onMessage={vi.fn()}
        />
    ));
    return { draft, update, byId, bare, onReport, onSave };
}
afterEach(() => vi.restoreAllMocks());

it("shares the first model across sections and blocks duplicates after trimming", () => {
    const { draft, onSave } = mount({
        ...blankDraft(),
        base_url: channel.base_url,
    });
    expect(get(save).disabled).toBe(true);
    type(".ch-first-model", "alpha");
    expect(get(save).disabled).toBe(false);
    get(".ch-first button:last-child").click();
    get(".ch-mtools button:nth-child(2)").click();
    type(".ch-mtable tbody tr:last-child input.ch-cell-in", " alpha ");
    expect(get(save).disabled).toBe(true);
    get(save).click();
    expect(onSave).not.toHaveBeenCalled();
    expect(get(".ch-model-hint").textContent).toBe(
        t.settings.channels.duplicateModel,
    );
    type(".ch-mtable tbody tr:last-child input.ch-cell-in", "beta");
    expect(draft().models.map((m) => m.model)).toEqual(["alpha", "beta"]);
    expect(get(save).disabled).toBe(false);
});

it("allows saving a disabled channel before fetching with environment credentials", async () => {
    const { byId, bare, onSave } = mount({
        ...blankDraft(),
        base_url: channel.base_url,
        cred: "env",
        key_env: "KEY",
    });
    get(".ch-first button").click();
    await flush();
    expect(byId).not.toHaveBeenCalled();
    expect(bare).not.toHaveBeenCalled();
    get(".ch-box-foot button").click();
    get(".ch-toggle input").click();
    get(save).click();
    expect(onSave).toHaveBeenCalledOnce();
});

it("fetches deduplicated names into the first model with only the explicit key", async () => {
    const { byId, bare, draft } = mount({
        ...blankDraft(),
        base_url: channel.base_url,
        api_key: " draft ",
    });
    bare.mockResolvedValue({
        at: "now",
        stage1: { verdict: "ok", models: ["alpha", " alpha ", ""] },
    });
    get(".ch-first button").click();
    await flush();
    expect(byId).not.toHaveBeenCalled();
    expect(bare).toHaveBeenCalledWith({
        base_url: channel.base_url,
        api_key: "draft",
        protocol: "auto",
        models: [],
    });
    expect(document.querySelectorAll(".ch-pick-item")).toHaveLength(1);
    get(".ch-pick-item input").click();
    get(".ch-box-foot .btn-primary").click();
    expect(draft().models[0].model).toBe("alpha");
    expect(get(".ch-first-model").value).toBe("alpha");
});

it.each([
    { base_url: "https://changed.example.org" },
    { protocol: "responses" },
    { clear_credentials: true },
    { cred: "env" as const, key_env: "OTHER" },
    { models: [{ ...channel.models[0], model: "beta" }] },
    { models: [{ ...channel.models[0], redirect_model: "beta" }] },
    { models: [{ ...channel.models[0], reasoning_effort: "high" }] },
])("hides saved verdicts and refuses id probes for %j", (patch) => {
    const { update, byId, bare } = mount();
    expect(get(badge)).toBeTruthy();
    update(patch);
    expect(get(badge)).toBeNull();
    expect(get(testButton).disabled).toBe(true);
    get(testButton).click();
    if (!("models" in patch)) get(".ch-mtools button").click();
    expect(byId).not.toHaveBeenCalled();
    expect(bare).not.toHaveBeenCalled();
});

it("tests the exact draft, keeps the result local, and drops late responses", async () => {
    const { update, byId, bare, onReport } = mount();
    update({ api_key: "new" });
    expect(get(badge)).toBeNull();
    const model = {
        ...channel.models[0],
        redirect_model: "real",
        reasoning_effort: "high",
    };
    update({
        models: [model],
        protocol: "responses",
        base_url: "https://new.example.org",
    });
    get(testButton).click();
    await flush();
    expect(byId).not.toHaveBeenCalled();
    expect(bare).toHaveBeenCalledWith({
        api_key: "new",
        models: [model],
        protocol: "responses",
        base_url: "https://new.example.org",
    });
    expect(get(badge)).toBeTruthy();
    expect(onReport).not.toHaveBeenCalled();
    let resolve!: (result: ProbeReport) => void;
    bare.mockReturnValueOnce(
        new Promise((done) => {
            resolve = done;
        }),
    );
    get(testButton).click();
    update({ api_key: "replacement" });
    resolve(report);
    await flush();
    expect(get(badge)).toBeNull();
});

it("uses id for an unchanged model and ignores a response after editing", async () => {
    const { update, byId, onReport } = mount();
    get(testButton).click();
    expect(byId).toHaveBeenCalledWith("a", ["alpha"]);
    update({ clear_credentials: true });
    await flush();
    expect(onReport).not.toHaveBeenCalled();
    expect(get(badge)).toBeNull();
});

it("fetches by id with a saved environment variable and rejects changes to its name", async () => {
    const saved = {
        ...channel,
        key_env: "PROVIDER_KEY",
        has_api_key: false,
        has_env_key: true,
        enabled: false,
        models: [],
    };
    const { update, byId, bare } = mount(draftOf(saved), saved);
    get(".ch-mtools button").click();
    await flush();
    expect(byId).toHaveBeenCalledWith("a", []);
    get(".ch-box-foot button").click();
    update({ key_env: "REPLACEMENT_KEY" });
    get(".ch-mtools button").click();
    await flush();
    expect(byId).toHaveBeenCalledOnce();
    expect(bare).not.toHaveBeenCalled();
});

it("keeps redirects and effort when the first local model name changes", () => {
    const model = {
        ...channel.models[0],
        redirect_model: "upstream",
        reasoning_effort: "high",
    };
    const { draft } = mount({
        ...draftOf(channel),
        models: [model, { ...blankModel(), model: "second" }],
    });
    get(".ch-nav-item").click();
    type(".ch-first-model", "renamed");
    expect(draft().models[0]).toEqual({ ...model, model: "renamed" });
    expect(draft().models[1].model).toBe("second");
});
