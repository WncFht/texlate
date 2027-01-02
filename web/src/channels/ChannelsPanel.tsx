// channels/ChannelsPanel —— BYOK 渠道卡面总编排（RouteBar / ChannelCard /
// ChannelDrawer / ProbeModal / SortModal / ConfirmDialog）。
// server 形态整面 403 → channelsOff 置位隐藏；非 403 失败展示错误态 + 重试按钮。

import {
    createEffect,
    createResource,
    createSignal,
    For,
    onMount,
    Show,
} from "solid-js";
import {
    api,
    apiErrText,
    type Channel,
    type ChannelPreset,
    type ChannelWrite,
    type ProbeReport,
} from "../api/client";
import Dialog from "../components/Dialog";
import Link from "../components/Link";
import { colonJoin, fmt, labelColon, t } from "../i18n";
import { settingsStore } from "../stores/settings";
import { toast } from "../stores/toastStore";
import ChannelCard from "./ChannelCard";
import ChannelDrawer from "./ChannelDrawer";
import ProbeModal from "./ProbeModal";
import RouteBar from "./RouteBar";
import SortModal from "./SortModal";
import {
    blankDraft,
    blankModel,
    draftOf,
    draftToWrite,
    PRIORITY_STEP,
    writeOf,
    type Draft,
    type DrawerSec,
} from "./model";

export default function ChannelsPanel(
    props: { skipInitialLoad?: boolean } = {},
) {
    const [draft, setDraft] = createSignal<Draft | null>(null);
    const [busy, setBusy] = createSignal("");
    const [probing, setProbing] = createSignal(false);
    const [probeOut, setProbeOut] = createSignal<Record<string, ProbeReport>>(
        {},
    );
    const [msg, setMsg] = createSignal("");
    const [msgErr, setMsgErr] = createSignal(false);
    const [loadErr, setLoadErr] = createSignal("");
    const [initialSection, setInitialSection] =
        createSignal<DrawerSec>("basic");
    const [probeModel, setProbeModel] = createSignal("");
    const [testId, setTestId] = createSignal("");
    const [sortIds, setSortIds] = createSignal<string[] | null>(null);
    const [delTarget, setDelTarget] = createSignal<Channel | null>(null);
    const [showGoHome, setShowGoHome] = createSignal(false);
    // 弹层内联错误——<dialog> top layer 会遮蔽外层 .form-msg，须在弹窗内部直接呈现
    const [drawerErr, setDrawerErr] = createSignal("");
    const [sortErr, setSortErr] = createSignal("");
    const [delErr, setDelErr] = createSignal("");
    let delCancelBtn: HTMLButtonElement | undefined;
    createEffect(() => {
        if (delTarget() !== null) queueMicrotask(() => delCancelBtn?.focus());
    });

    const loadChannels = async () => {
        setLoadErr("");
        try {
            await settingsStore.refreshChannels();
        } catch (e) {
            setLoadErr(apiErrText(e));
        }
    };

    onMount(() => {
        if (!settingsStore.serverMode()) {
            if (!props.skipInitialLoad) void loadChannels();
            void settingsStore.refreshChannelPresets();
        }
    });

    const ep = () => t.settings.channels;
    const view = () => settingsStore.channels();
    const channels = () =>
        [...(view()?.channels ?? [])].sort((a, b) => b.priority - a.priority);
    const [runtime, { refetch }] = createResource(view, () =>
        api.channelRuntime(),
    );
    const presets = () => settingsStore.channelPresets();
    const reportOf = (c: Channel) => probeOut()[c.id] ?? c.last_probe ?? null;
    const presetName = (id: string): string =>
        presets().find((p) => p.id === id)?.name ?? (id === "custom" ? "" : id);
    const testChannel = () => {
        const id = testId();
        return id ? (channels().find((c) => c.id === id) ?? null) : null;
    };

    const showMsg = (text: string, isErr = false) => {
        setMsgErr(isErr);
        setMsg(text);
    };

    const saveTable = async (rows: ChannelWrite[]) => {
        const numbered = rows.map((r, i) => ({
            ...r,
            priority: (rows.length - i) * PRIORITY_STEP,
        }));
        await settingsStore.saveChannels(numbered);
    };

    const mergeProbeReport = (cid: string, r: ProbeReport) =>
        setProbeOut((m) => {
            const prev =
                m[cid] ?? channels().find((c) => c.id === cid)?.last_probe;
            return {
                ...m,
                [cid]: prev
                    ? {
                          ...r,
                          models: {
                              ...(prev.models ?? {}),
                              ...(r.models ?? {}),
                          },
                      }
                    : r,
            };
        });

    const saveRoute = async (
        channel_id: string,
        model: string,
    ): Promise<boolean> => {
        if (busy()) return false;
        setBusy("route");
        setMsg("");
        setMsgErr(false);
        setShowGoHome(false);
        try {
            await settingsStore.setChannelRoute({ channel_id, model });
            toast.ok(ep().routeSaved);
            return true;
        } catch (e) {
            const error = colonJoin(ep().routeFailed, apiErrText(e));
            showMsg(error, true);
            toast.err(error);
            return false;
        } finally {
            setBusy("");
        }
    };

    const toggleEnabled = async (c: Channel) => {
        if (busy()) return;
        setBusy(c.id);
        setMsg("");
        setMsgErr(false);
        setShowGoHome(false);
        try {
            await saveTable(
                channels().map((x) => ({
                    ...writeOf(x),
                    enabled: x.id === c.id ? !x.enabled : x.enabled,
                })),
            );
            toast.ok(c.enabled ? ep().toggledOff : ep().toggledOn);
        } catch (e) {
            showMsg(colonJoin(ep().saveFailed, apiErrText(e)), true);
        } finally {
            setBusy("");
        }
    };

    const confirmDelete = async () => {
        const c = delTarget();
        if (!c || busy()) return;
        setBusy(c.id);
        setMsg("");
        setMsgErr(false);
        setShowGoHome(false);
        setDelErr("");
        try {
            await saveTable(
                channels()
                    .filter((x) => x.id !== c.id)
                    .map(writeOf),
            );
            setDelTarget(null);
            setDelErr("");
            toast.ok(ep().deletedOk);
        } catch (e) {
            const text = colonJoin(ep().saveFailed, apiErrText(e));
            setDelErr(text);
            showMsg(text, true);
        } finally {
            setBusy("");
        }
    };

    const openPreset = (p: ChannelPreset) => {
        setDrawerErr("");
        setInitialSection("basic");
        setDraft({
            ...blankDraft(),
            preset: p.id,
            name: p.name,
            base_url: p.base_url,
            protocol: p.protocol,
            key_env: p.key_env,
            models: p.models.length
                ? [{ ...blankModel(), model: p.models[0] }]
                : [],
        });
    };

    const saveDraft = async (testAfter = false) => {
        const d = draft();
        if (!d || busy()) return;
        setBusy("draft");
        setMsg("");
        setDrawerErr("");
        setShowGoHome(false);
        try {
            const prevIds = new Set(channels().map((c) => c.id));
            const rows = channels().map(writeOf);
            const w = draftToWrite(d);
            const idx = rows.findIndex((x) => x.id === d.id);
            if (idx >= 0) rows[idx] = w;
            else rows.push(w);
            await saveTable(rows);
            setProbeOut({});
            setDraft(null);
            setDrawerErr("");
            setShowGoHome(true);
            toast.ok(ep().savedOk);
            if (testAfter) {
                const targetId =
                    d.id ||
                    channels().find((c) => !prevIds.has(c.id))?.id ||
                    "";
                if (targetId) {
                    const firstEnabled =
                        w.models?.find((m) => m.enabled !== false)?.model ?? "";
                    setProbeModel(firstEnabled);
                    setTestId(targetId);
                }
            }
        } catch (e) {
            const text = colonJoin(ep().saveFailed, apiErrText(e));
            setDrawerErr(text);
            showMsg(text, true);
        } finally {
            setBusy("");
        }
    };

    const saveSort = async () => {
        const ids = sortIds();
        if (!ids || busy()) return;
        const byId = new Map(channels().map((c) => [c.id, c]));
        const rows = ids
            .map((id) => byId.get(id))
            .filter((c): c is Channel => !!c)
            .map(writeOf);
        setBusy("sort");
        setSortErr("");
        try {
            await saveTable(rows);
            setSortIds(null);
            setSortErr("");
            toast.ok(ep().sortSavedOk);
        } catch (e) {
            const text = colonJoin(ep().saveFailed, apiErrText(e));
            setSortErr(text);
            showMsg(text, true);
        } finally {
            setBusy("");
        }
    };

    return (
        <Show when={!settingsStore.channelsOff()}>
            <section class="chs" aria-label={ep().title}>
                <h2>
                    {ep().title}
                    <em class="muted">{ep().hint}</em>
                </h2>
                <Show
                    when={
                        settingsStore.envOverride()?.active
                            ? settingsStore.envOverride()
                            : null
                    }
                >
                    {(ov) => (
                        <p class="settings-readonly" role="status">
                            {fmt(ep().envOverrideWarn, {
                                model: ov().effective_model || "—",
                            })}
                        </p>
                    )}
                </Show>
                <Show when={loadErr()}>
                    <p class="form-error" role="alert">
                        {labelColon(ep().loadFailed)}
                        {loadErr()}{" "}
                        <button
                            type="button"
                            class="btn-ghost"
                            onClick={() => void loadChannels()}
                        >
                            {t.home.retry}
                        </button>
                    </p>
                </Show>
                <Show
                    when={view()}
                    fallback={
                        <Show when={!loadErr()}>
                            <div
                                class="skel-rows"
                                aria-busy="true"
                                aria-label={t.pane.loading}
                            >
                                <i />
                                <i />
                            </div>
                        </Show>
                    }
                >
                    {(v) => (
                        <>
                            <div class="ch-foot">
                                <button
                                    type="button"
                                    class={
                                        channels().length
                                            ? "btn-ghost"
                                            : "btn-primary"
                                    }
                                    disabled={!!busy()}
                                    onClick={() => {
                                        setDrawerErr("");
                                        setInitialSection("basic");
                                        setDraft(blankDraft());
                                    }}
                                >
                                    {ep().add}
                                </button>
                                <Show when={channels().length > 1}>
                                    <button
                                        type="button"
                                        class="btn-ghost"
                                        onClick={() => {
                                            setSortErr("");
                                            setSortIds(
                                                channels().map((c) => c.id),
                                            );
                                        }}
                                    >
                                        {ep().sort}
                                    </button>
                                </Show>
                            </div>
                            <Show when={runtime.error}>
                                <p class="form-error">
                                    {ep().runtimeError}{" "}
                                    <button
                                        type="button"
                                        class="btn-ghost"
                                        onClick={() => void refetch()}
                                    >
                                        {t.home.retry}
                                    </button>
                                </p>
                            </Show>
                            <Show
                                when={channels().length}
                                fallback={
                                    <div class="ch-empty-presets">
                                        <p class="muted">{ep().empty}</p>
                                        <Show when={presets().length}>
                                            <div class="ch-preset-grid">
                                                <span class="muted">
                                                    {ep().quickPresets}
                                                </span>
                                                <For
                                                    each={presets().filter(
                                                        (p) =>
                                                            p.id !== "gateway",
                                                    )}
                                                >
                                                    {(p) => (
                                                        <button
                                                            type="button"
                                                            class="btn-ghost"
                                                            onClick={() =>
                                                                openPreset(p)
                                                            }
                                                        >
                                                            {p.name}
                                                        </button>
                                                    )}
                                                </For>
                                            </div>
                                        </Show>
                                    </div>
                                }
                            >
                                <RouteBar
                                    view={v()}
                                    channels={channels()}
                                    busy={!!busy()}
                                    onSelect={saveRoute}
                                />
                                <ul class="ch-list">
                                    <For each={channels()}>
                                        {(c) => (
                                            <ChannelCard
                                                channel={c}
                                                presetName={presetName(
                                                    c.preset,
                                                )}
                                                active={v().active_id === c.id}
                                                cooling={v().cooling.includes(
                                                    c.id,
                                                )}
                                                route={v().route}
                                                report={reportOf(c)}
                                                busy={!!busy()}
                                                probing={probing()}
                                                onToggleEnabled={() =>
                                                    void toggleEnabled(c)
                                                }
                                                onPin={(model) =>
                                                    void saveRoute(c.id, model)
                                                }
                                                runtime={
                                                    runtime.error
                                                        ? undefined
                                                        : runtime()?.models
                                                }
                                                onProbe={(model) => {
                                                    setProbeModel(model ?? "");
                                                    setTestId(c.id);
                                                }}
                                                onManage={() => {
                                                    setInitialSection("models");
                                                    setDrawerErr("");
                                                    setDraft(draftOf(c));
                                                }}
                                                onEdit={() => {
                                                    setInitialSection("basic");
                                                    setDrawerErr("");
                                                    setDraft(draftOf(c));
                                                }}
                                                onDelete={() => {
                                                    setDelErr("");
                                                    setDelTarget(c);
                                                }}
                                            />
                                        )}
                                    </For>
                                </ul>
                            </Show>
                        </>
                    )}
                </Show>
                <Show when={msg() || showGoHome()}>
                    <p
                        class="form-msg"
                        classList={{ err: msgErr() }}
                        role={msgErr() ? "alert" : "status"}
                    >
                        {msg() || ep().savedOk}{" "}
                        <Show when={showGoHome() && !msgErr()}>
                            <Link to={{ page: "home" }}>
                                {ep().goHomeTranslate}
                            </Link>
                        </Show>
                    </p>
                </Show>

                <ChannelDrawer
                    initialSection={initialSection()}
                    draft={draft()}
                    channels={channels()}
                    presets={presets()}
                    busy={busy() === "draft"}
                    error={drawerErr()}
                    reportOf={reportOf}
                    onReport={mergeProbeReport}
                    onUpdate={(patch) =>
                        setDraft((d) => (d ? { ...d, ...patch } : d))
                    }
                    onSave={() => void saveDraft(false)}
                    onSaveAndTest={() => void saveDraft(true)}
                    onClose={() => {
                        setDrawerErr("");
                        setDraft(null);
                    }}
                    onMessage={showMsg}
                />

                <ProbeModal
                    initialModel={probeModel()}
                    channel={testChannel()}
                    onReport={mergeProbeReport}
                    onError={(text) => showMsg(text, true)}
                    onProbingChange={setProbing}
                    onClose={() => setTestId("")}
                />

                <SortModal
                    ids={sortIds()}
                    channels={channels()}
                    busy={busy() === "sort"}
                    error={sortErr()}
                    onReorder={setSortIds}
                    onSave={() => void saveSort()}
                    onClose={() => {
                        setSortErr("");
                        setSortIds(null);
                    }}
                />

                <Dialog
                    open={delTarget() !== null}
                    onClose={() => {
                        setDelErr("");
                        setDelTarget(null);
                    }}
                    busy={!!busy()}
                    role="alertdialog"
                    ariaLabel={ep().delTitle}
                >
                    <div class="tx-confirm-box">
                        <h3 class="tx-confirm-title">{ep().delTitle}</h3>
                        <p class="tx-confirm-desc">
                            {delTarget()
                                ? fmt(ep().delConfirm, {
                                      label:
                                          delTarget()!.name || delTarget()!.id,
                                  })
                                : ""}
                        </p>
                        <Show when={delErr()}>
                            <p class="form-error" role="alert">
                                {delErr()}
                            </p>
                        </Show>
                        <div class="tx-confirm-foot">
                            <button
                                type="button"
                                class="btn-ghost"
                                autofocus
                                ref={(el) => (delCancelBtn = el)}
                                disabled={!!busy()}
                                onClick={() => {
                                    setDelErr("");
                                    setDelTarget(null);
                                }}
                            >
                                {ep().cancel}
                            </button>
                            <button
                                type="button"
                                class="btn-primary btn-danger"
                                disabled={!!busy()}
                                onClick={() => void confirmDelete()}
                            >
                                {ep().del}
                            </button>
                        </div>
                    </div>
                </Dialog>
            </section>
        </Show>
    );
}
