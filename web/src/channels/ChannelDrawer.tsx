// channels/ChannelDrawer —— 渠道编辑/新建右侧抽屉（基本 / 凭据 / 模型三节），
// 凭据节支持显式 clear_credentials 清空已存凭据；外层走原生 <Dialog variant="drawer">。

import { createEffect, createSignal, For, Show } from "solid-js";
import type {
    Channel,
    ChannelPreset,
    ProbeModelReport,
    ProbeReport,
} from "../api/client";
import { apiErrText } from "../api/client";
import Dialog, { ConfirmDialog } from "../components/Dialog";
import Icon from "../components/Icon";
import Segmented from "../components/Segmented";
import { colonJoin, fmt, t } from "../i18n";
import { API_DIALECTS, segOptsWithCurrent } from "../options";
import { settingsStore } from "../stores/settings";
import FetchModelsModal from "./FetchModelsModal";
import ModelTable from "./ModelTable";
import {
    blankModel,
    concOf,
    MAX_CONC,
    MAX_MODELS,
    type Draft,
    type DrawerSec,
    type FetchState,
} from "./model";

export default function ChannelDrawer(props: {
    draft: Draft | null;
    channels: Channel[];
    presets: ChannelPreset[];
    busy: boolean;
    error?: string;
    reportOf(c: Channel): ProbeReport | null;
    onReport?(channelId: string, report: ProbeReport): void;
    onUpdate(patch: Partial<Draft>): void;
    onSave(): void;
    onClose(): void;
    onMessage(text: string, isErr?: boolean): void;
}) {
    const [sec, setSec] = createSignal<DrawerSec>("basic");
    const [fetchSt, setFetchSt] = createSignal<FetchState | null>(null);
    const [testingModel, setTestingModel] = createSignal<string | null>(null);
    const [confirmDiscard, setConfirmDiscard] = createSignal(false);
    const ep = () => t.settings.channels;

    // 打开沿重置分节与获取弹窗态；关闭沿清理 fetchSt/testingModel，防止下次进入残留旧状态
    let wasOpen = false;
    let initialSnap = "";
    createEffect(() => {
        const isOpen = props.draft !== null;
        if (isOpen && !wasOpen) {
            initialSnap = JSON.stringify(props.draft);
            setSec("basic");
            setFetchSt(null);
            setTestingModel(null);
            setConfirmDiscard(false);
        } else if (!isOpen && wasOpen) {
            initialSnap = "";
            setFetchSt(null);
            setTestingModel(null);
            setConfirmDiscard(false);
        }
        wasOpen = isOpen;
    });

    const isDirty = () =>
        props.draft !== null && JSON.stringify(props.draft) !== initialSnap;

    const handleClose = () => {
        if (props.busy || fetchSt() !== null || confirmDiscard()) return;
        if (isDirty()) {
            setConfirmDiscard(true);
            return;
        }
        setFetchSt(null);
        props.onClose();
    };

    const presetOf = (id: string) => props.presets.find((p) => p.id === id);

    const savedChannel = () => {
        const id = props.draft?.id;
        return id ? props.channels.find((x) => x.id === id) : undefined;
    };

    const hasStoredCred = () => {
        const s = savedChannel();
        return !!(s && (s.has_api_key || s.key_env));
    };

    // 凭据字段块：新建模式在「基本」首屏直显，与「凭据」节共享同一渲染逻辑
    const renderCredFields = (d: () => Draft) => (
        <div class="settings-field">
            <span>
                {ep().cred}
                <Show when={d().id}>
                    <em class="muted">{ep().credHint}</em>
                </Show>
            </span>
            <Segmented
                options={[
                    { value: "key", label: ep().credKey },
                    { value: "env", label: ep().credEnv },
                ]}
                value={d().cred}
                onChange={(v) =>
                    props.onUpdate({
                        cred: v as Draft["cred"],
                        clear_credentials: false,
                    })
                }
                ariaLabel={ep().cred}
            />
            <div class="ch-cred-row">
                <Show
                    when={d().cred === "key"}
                    fallback={
                        <input
                            value={d().key_env}
                            placeholder={ep().envPh}
                            aria-label={ep().credEnv}
                            onInput={(e) =>
                                props.onUpdate({
                                    key_env: e.currentTarget.value,
                                    clear_credentials: false,
                                })
                            }
                        />
                    }
                >
                    <input
                        type="password"
                        autocomplete="off"
                        value={d().api_key}
                        aria-label={t.settings.apiKey}
                        placeholder={
                            savedChannel()?.has_api_key
                                ? ep().keyPh
                                : t.settings.apiKey
                        }
                        onInput={(e) =>
                            props.onUpdate({
                                api_key: e.currentTarget.value,
                                clear_credentials: false,
                            })
                        }
                    />
                </Show>
                <Show when={hasStoredCred()}>
                    <button
                        type="button"
                        class="btn-ghost"
                        disabled={d().clear_credentials}
                        onClick={() =>
                            props.onUpdate({
                                api_key: "",
                                key_env: "",
                                clear_credentials: true,
                            })
                        }
                    >
                        {ep().credClear}
                    </button>
                </Show>
            </div>
            <Show when={d().clear_credentials}>
                <em class="muted">{ep().credCleared}</em>
            </Show>
        </div>
    );

    const applyPreset = (presetId: string) => {
        const d = props.draft;
        const next = presetOf(presetId);
        if (!d || !next) {
            props.onUpdate({ preset: presetId });
            return;
        }
        const prev = presetOf(d.preset);
        const patch: Partial<Draft> = { preset: presetId };
        if (!d.base_url.trim() || d.base_url === prev?.base_url)
            patch.base_url = next.base_url;
        if (!d.name.trim() || d.name === prev?.name) patch.name = next.name;
        if (!d.protocol || d.protocol === prev?.protocol)
            patch.protocol = next.protocol;
        if (
            d.cred === "env" &&
            (!d.key_env.trim() || d.key_env === prev?.key_env)
        )
            patch.key_env = next.key_env;
        props.onUpdate(patch);
    };

    const modelStatus = (name: string): ProbeModelReport | null => {
        const c = savedChannel();
        const rep = c ? props.reportOf(c) : null;
        return rep?.models?.[name] ?? null;
    };

    const fetchModels = async () => {
        const d = props.draft;
        if (!d || fetchSt()?.kind === "loading") return;
        setFetchSt({ kind: "loading" });
        try {
            let r: ProbeReport;
            const saved = savedChannel();
            const urlSame =
                !!saved &&
                d.base_url.trim().replace(/\/+$/, "") ===
                    saved.base_url.replace(/\/+$/, "");
            if (d.cred === "key" && d.api_key.trim()) {
                r = await settingsStore.probeChannelBare({
                    base_url: d.base_url.trim(),
                    api_key: d.api_key.trim(),
                    protocol: d.protocol,
                    models: [],
                });
            } else if (d.id && urlSame) {
                r = await settingsStore.probeChannel(d.id, []);
            } else {
                setFetchSt({ kind: "error", text: ep().fetchNeedSave });
                return;
            }
            const list = r.stage1?.models ?? [];
            if (!list.length) {
                setFetchSt({
                    kind: "error",
                    text: fmt(ep().fetchError, {
                        detail: r.stage1?.detail || r.stage1?.verdict || "",
                    }),
                });
                return;
            }
            setFetchSt({
                kind: "list",
                models: list,
                checked: new Set<string>(),
            });
        } catch (e) {
            setFetchSt({ kind: "error", text: apiErrText(e) });
        }
    };

    const existingModelNames = () =>
        new Set((props.draft?.models ?? []).map((m) => m.model));

    const remainingModelSlots = () =>
        Math.max(0, MAX_MODELS - (props.draft?.models.length ?? 0));

    const fetchToggle = (name: string, on: boolean) => {
        const st = fetchSt();
        if (st?.kind !== "list") return;
        const checked = new Set(st.checked);
        if (on) {
            if (
                existingModelNames().has(name) ||
                checked.size >= remainingModelSlots()
            )
                return;
            checked.add(name);
        } else {
            checked.delete(name);
        }
        setFetchSt({ ...st, checked });
    };

    const testSavedModel = async (name: string) => {
        const saved = savedChannel();
        if (!saved || !name || testingModel()) return;
        setTestingModel(name);
        try {
            const r = await settingsStore.probeChannel(saved.id, [name]);
            props.onReport?.(saved.id, r);
        } catch (e) {
            props.onMessage(colonJoin(ep().probeFailed, apiErrText(e)), true);
        } finally {
            setTestingModel(null);
        }
    };

    const fetchConfirm = () => {
        const st = fetchSt();
        const d = props.draft;
        if (st?.kind !== "list" || !d) return;
        const have = new Set(d.models.map((m) => m.model));
        const add = [...st.checked]
            .filter((n) => !have.has(n))
            .map((n) => ({ ...blankModel(), model: n }));
        props.onUpdate({ models: [...d.models, ...add].slice(0, MAX_MODELS) });
        setFetchSt(null);
    };

    const exportModels = async () => {
        const d = props.draft;
        if (!d) return;
        const rows = d.models
            .filter((m) => m.model.trim())
            .map((m) => {
                const red = (m.redirect_model ?? "").trim();
                return red ? `${m.model.trim()},${red}` : m.model.trim();
            });
        if (!rows.length) return;
        const lines = rows.join("\n");
        try {
            await navigator.clipboard.writeText(lines);
            props.onMessage(fmt(ep().exported, { n: rows.length }));
        } catch {
            const ta = document.createElement("textarea");
            ta.value = lines;
            document.body.appendChild(ta);
            ta.select();
            const copied = document.execCommand("copy");
            ta.remove();
            if (copied) props.onMessage(fmt(ep().exported, { n: rows.length }));
            else props.onMessage(ep().exportFail, true);
        }
    };

    return (
        <>
            <Dialog
                open={props.draft !== null}
                onClose={handleClose}
                busy={props.busy || fetchSt() !== null || confirmDiscard()}
                variant="drawer"
                ariaLabel={props.draft?.id ? ep().editTitle : ep().addTitle}
            >
                <Show when={props.draft}>
                    {(d) => (
                        <div class="ch-drawer">
                            <header class="ch-drawer-head">
                                <h3>
                                    {d().id ? ep().editTitle : ep().addTitle}
                                </h3>
                                <button
                                    type="button"
                                    class="ch-x"
                                    aria-label={ep().close}
                                    title={ep().close}
                                    disabled={props.busy || fetchSt() !== null}
                                    onClick={handleClose}
                                >
                                    <Icon name="close" size={14} />
                                </button>
                            </header>
                            <div class="ch-drawer-body">
                                <nav class="ch-nav">
                                    <For
                                        each={
                                            [
                                                ["basic", ep().secBasic],
                                                ["cred", ep().secCred],
                                                ["models", ep().secModels],
                                            ] as [DrawerSec, string][]
                                        }
                                    >
                                        {([key, label]) => (
                                            <button
                                                type="button"
                                                class="ch-nav-item"
                                                classList={{
                                                    on: sec() === key,
                                                }}
                                                onClick={() => setSec(key)}
                                            >
                                                {label}
                                            </button>
                                        )}
                                    </For>
                                </nav>
                                <div class="ch-sec">
                                    <Show when={sec() === "basic"}>
                                        <label>
                                            <span>{ep().preset}</span>
                                            <select
                                                class="tx-select"
                                                value={d().preset}
                                                onChange={(e) =>
                                                    applyPreset(
                                                        e.currentTarget.value,
                                                    )
                                                }
                                            >
                                                <Show
                                                    when={!presetOf(d().preset)}
                                                >
                                                    <option value={d().preset}>
                                                        {d().preset}
                                                    </option>
                                                </Show>
                                                <For
                                                    each={[
                                                        ...props.presets,
                                                        ...(presetOf("custom")
                                                            ? []
                                                            : [
                                                                  {
                                                                      id: "custom",
                                                                      name: "Custom",
                                                                      protocol:
                                                                          "auto",
                                                                      base_url:
                                                                          "",
                                                                      models: [],
                                                                      key_env:
                                                                          "",
                                                                      has_env_key: false,
                                                                  } satisfies ChannelPreset,
                                                              ]),
                                                    ]}
                                                >
                                                    {(p) => (
                                                        <option value={p.id}>
                                                            {p.name}
                                                        </option>
                                                    )}
                                                </For>
                                            </select>
                                        </label>
                                        <label>
                                            <span>{ep().name}</span>
                                            <input
                                                value={d().name}
                                                placeholder={ep().namePh}
                                                onInput={(e) =>
                                                    props.onUpdate({
                                                        name: e.currentTarget
                                                            .value,
                                                    })
                                                }
                                            />
                                        </label>
                                        <label>
                                            <span>{t.settings.baseUrl}</span>
                                            <input
                                                type="url"
                                                placeholder="https://…/v1"
                                                value={d().base_url}
                                                onInput={(e) =>
                                                    props.onUpdate({
                                                        base_url:
                                                            e.currentTarget
                                                                .value,
                                                    })
                                                }
                                            />
                                        </label>
                                        {/* 新建渠道首屏直显凭据输入，避免初次配置误存无 Key 渠道 */}
                                        <Show when={!d().id}>
                                            {renderCredFields(d)}
                                        </Show>
                                        <div class="settings-field">
                                            <span>{t.settings.dialect}</span>
                                            <Segmented
                                                options={segOptsWithCurrent(
                                                    API_DIALECTS,
                                                    d().protocol,
                                                    (x) =>
                                                        x === "auto"
                                                            ? t.settings
                                                                  .dialectAuto
                                                            : x,
                                                )}
                                                value={d().protocol}
                                                onChange={(v) =>
                                                    props.onUpdate({
                                                        protocol: v,
                                                    })
                                                }
                                                ariaLabel={t.settings.dialect}
                                            />
                                        </div>
                                        <label>
                                            <span>{ep().maxConc}</span>
                                            <input
                                                type="number"
                                                min={1}
                                                max={MAX_CONC}
                                                placeholder={ep().maxConcPh}
                                                value={
                                                    d().max_concurrency ?? ""
                                                }
                                                onInput={(e) =>
                                                    props.onUpdate({
                                                        max_concurrency: concOf(
                                                            e.currentTarget
                                                                .value,
                                                        ),
                                                    })
                                                }
                                            />
                                        </label>
                                        <label class="ch-toggle">
                                            <input
                                                type="checkbox"
                                                checked={d().enabled}
                                                onChange={(e) =>
                                                    props.onUpdate({
                                                        enabled:
                                                            e.currentTarget
                                                                .checked,
                                                    })
                                                }
                                            />
                                            {ep().enabledTip}
                                        </label>
                                    </Show>

                                    <Show when={sec() === "cred"}>
                                        {renderCredFields(d)}
                                    </Show>

                                    <Show when={sec() === "models"}>
                                        <ModelTable
                                            models={d().models}
                                            baseUrl={d().base_url}
                                            fetching={
                                                fetchSt()?.kind === "loading"
                                            }
                                            modelStatus={modelStatus}
                                            testingModel={testingModel()}
                                            onTestModel={
                                                savedChannel()
                                                    ? (name) =>
                                                          void testSavedModel(
                                                              name,
                                                          )
                                                    : undefined
                                            }
                                            onChange={(models) =>
                                                props.onUpdate({ models })
                                            }
                                            onFetch={() => void fetchModels()}
                                            onExport={() => void exportModels()}
                                        />
                                    </Show>
                                </div>
                            </div>
                            <Show when={props.error}>
                                <p
                                    class="form-error ch-drawer-err"
                                    role="alert"
                                >
                                    {props.error}
                                </p>
                            </Show>
                            <footer class="ch-drawer-foot">
                                <button
                                    type="button"
                                    class="btn-primary"
                                    disabled={
                                        props.busy || !d().base_url.trim()
                                    }
                                    onClick={() => props.onSave()}
                                >
                                    {props.busy ? t.settings.saving : ep().save}
                                </button>
                                <button
                                    type="button"
                                    class="btn-ghost"
                                    disabled={props.busy || fetchSt() !== null}
                                    onClick={handleClose}
                                >
                                    {ep().cancel}
                                </button>
                            </footer>
                        </div>
                    )}
                </Show>
            </Dialog>
            <FetchModelsModal
                state={fetchSt()}
                maxSelect={remainingModelSlots()}
                existingNames={existingModelNames()}
                onToggle={fetchToggle}
                onConfirm={fetchConfirm}
                onClose={() => setFetchSt(null)}
            />
            <ConfirmDialog
                open={confirmDiscard()}
                title={ep().close}
                description={ep().discardConfirm}
                confirmLabel={ep().close}
                cancelLabel={ep().cancel}
                danger
                onCancel={() => setConfirmDiscard(false)}
                onConfirm={() => {
                    setConfirmDiscard(false);
                    setFetchSt(null);
                    props.onClose();
                }}
            />
        </>
    );
}
