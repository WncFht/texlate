// channels/ChannelsPanel —— BYOK 渠道卡面总编排（RouteBar / ChannelCard /
// ChannelDrawer / ProbeModal / SortModal / ConfirmDialog）。
// server 形态整面 403 → channelsOff 置位隐藏；非 403 失败展示错误态 + 重试按钮。

import { createSignal, For, onMount, Show } from "solid-js";
import {
    apiErrText,
    type Channel,
    type ChannelWrite,
    type ProbeReport,
} from "../api/client";
import { ConfirmDialog } from "../components/Dialog";
import { colonJoin, fmt, labelColon, t } from "../i18n";
import { settingsStore } from "../stores/settings";
import ChannelCard from "./ChannelCard";
import ChannelDrawer from "./ChannelDrawer";
import ProbeModal from "./ProbeModal";
import RouteBar from "./RouteBar";
import SortModal from "./SortModal";
import {
    blankDraft,
    draftOf,
    draftToWrite,
    PRIORITY_STEP,
    writeOf,
    type Draft,
} from "./model";

export default function ChannelsPanel(props: { skipInitialLoad?: boolean } = {}) {
    const [draft, setDraft] = createSignal<Draft | null>(null);
    const [busy, setBusy] = createSignal("");
    const [probing, setProbing] = createSignal(false);
    const [probeOut, setProbeOut] = createSignal<Record<string, ProbeReport>>(
        {},
    );
    const [msg, setMsg] = createSignal("");
    const [msgErr, setMsgErr] = createSignal(false);
    const [loadErr, setLoadErr] = createSignal("");
    const [testId, setTestId] = createSignal("");
    const [sortIds, setSortIds] = createSignal<string[] | null>(null);
    const [delTarget, setDelTarget] = createSignal<Channel | null>(null);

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
    const presets = () => settingsStore.channelPresets();
    const reportOf = (c: Channel) => probeOut()[c.id] ?? c.last_probe ?? null;
    const presetName = (id: string): string =>
        presets().find((p) => p.id === id)?.name ??
        (id === "custom" ? "" : id);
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
            const prev = m[cid];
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
        try {
            await settingsStore.setChannelRoute({ channel_id, model });
            showMsg(ep().routeSaved);
            return true;
        } catch (e) {
            showMsg(colonJoin(ep().routeFailed, apiErrText(e)), true);
            return false;
        } finally {
            setBusy("");
        }
    };

    const toggleEnabled = async (c: Channel) => {
        if (busy()) return;
        setBusy(c.id);
        setMsg("");
        try {
            await saveTable(
                channels().map((x) => ({
                    ...writeOf(x),
                    enabled: x.id === c.id ? !x.enabled : x.enabled,
                })),
            );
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
        try {
            await saveTable(
                channels()
                    .filter((x) => x.id !== c.id)
                    .map(writeOf),
            );
            setDelTarget(null);
        } catch (e) {
            showMsg(colonJoin(ep().saveFailed, apiErrText(e)), true);
        } finally {
            setBusy("");
        }
    };

    const saveDraft = async () => {
        const d = draft();
        if (!d || busy()) return;
        setBusy("draft");
        setMsg("");
        try {
            const rows = channels().map(writeOf);
            const w = draftToWrite(d);
            const idx = rows.findIndex((x) => x.id === d.id);
            if (idx >= 0) rows[idx] = w;
            else rows.push(w);
            await saveTable(rows);
            setDraft(null);
        } catch (e) {
            showMsg(colonJoin(ep().saveFailed, apiErrText(e)), true);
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
        try {
            await saveTable(rows);
            setSortIds(null);
        } catch (e) {
            showMsg(colonJoin(ep().saveFailed, apiErrText(e)), true);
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
                            <p class="muted">{t.pane.loading}</p>
                        </Show>
                    }
                >
                    {(v) => (
                        <>
                            <RouteBar
                                view={v()}
                                channels={channels()}
                                busy={!!busy()}
                                onSelect={saveRoute}
                            />
                            <Show
                                when={channels().length > 0}
                                fallback={
                                    <p class="muted">
                                        {ep().empty}{" "}
                                        <button
                                            type="button"
                                            class="btn-primary"
                                            onClick={() =>
                                                setDraft(blankDraft())
                                            }
                                        >
                                            {ep().addTitle}
                                        </button>
                                    </p>
                                }
                            >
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
                                                pinned={
                                                    v().route.channel_id ===
                                                    c.id
                                                }
                                                report={reportOf(c)}
                                                busy={!!busy()}
                                                probing={probing()}
                                                onToggleEnabled={() =>
                                                    void toggleEnabled(c)
                                                }
                                                onPin={() =>
                                                    void saveRoute(c.id, "")
                                                }
                                                onProbe={() => setTestId(c.id)}
                                                onEdit={() =>
                                                    setDraft(draftOf(c))
                                                }
                                                onDelete={() => setDelTarget(c)}
                                            />
                                        )}
                                    </For>
                                </ul>
                            </Show>
                            <div class="ch-foot">
                                <button
                                    type="button"
                                    class="btn-ghost"
                                    onClick={() => setDraft(blankDraft())}
                                >
                                    {ep().add}
                                </button>
                                <Show when={channels().length > 1}>
                                    <button
                                        type="button"
                                        class="btn-ghost"
                                        onClick={() =>
                                            setSortIds(
                                                channels().map((c) => c.id),
                                            )
                                        }
                                    >
                                        {ep().sort}
                                    </button>
                                </Show>
                            </div>
                        </>
                    )}
                </Show>
                <Show when={msg()}>
                    <p
                        class="form-msg"
                        classList={{ err: msgErr() }}
                        role={msgErr() ? "alert" : "status"}
                    >
                        {msg()}
                    </p>
                </Show>

                <ChannelDrawer
                    draft={draft()}
                    channels={channels()}
                    presets={presets()}
                    busy={busy() === "draft"}
                    reportOf={reportOf}
                    onReport={mergeProbeReport}
                    onUpdate={(patch) =>
                        setDraft((d) => (d ? { ...d, ...patch } : d))
                    }
                    onSave={() => void saveDraft()}
                    onClose={() => setDraft(null)}
                    onMessage={showMsg}
                />

                <ProbeModal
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
                    onReorder={setSortIds}
                    onSave={() => void saveSort()}
                    onClose={() => setSortIds(null)}
                />

                <ConfirmDialog
                    open={delTarget() !== null}
                    title={ep().delTitle}
                    description={
                        delTarget()
                            ? fmt(ep().delConfirm, {
                                  label:
                                      delTarget()!.name || delTarget()!.id,
                              })
                            : ""
                    }
                    confirmLabel={ep().del}
                    cancelLabel={ep().cancel}
                    danger={true}
                    busy={!!busy()}
                    onCancel={() => setDelTarget(null)}
                    onConfirm={() => void confirmDelete()}
                />
            </section>
        </Show>
    );
}
