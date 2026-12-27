// Settings —— 渠道（channels.json）是唯一端点/凭据配置面，居首；
// 下方表单只剩任务策略/外观键（key 与端点不落地 settings）。

import { createSignal, onCleanup, onMount, Show, For } from "solid-js";
import { settingsStore } from "../stores/settings";
import ChannelsPanel from "../channels/ChannelsPanel";
import Segmented from "../components/Segmented";
import { errText, type Settings as SettingsSnapshot } from "../api/client";
import {
    clampConcurrency,
    ENGINES,
    segOptsWithCurrent,
    TARGET_LANGS,
} from "../options";
import {
    colonJoin,
    langChoice,
    listJoin,
    setLang,
    t,
    type LangChoice,
} from "../i18n";
import { PAPER_LABEL, PAPER_THEME_IDS } from "../theme/palette";

export default function Settings() {
    const [targetLang, setTargetLang] = createSignal("zh-CN");
    const [glossary, setGlossary] = createSignal("");
    const [engine, setEngine] = createSignal("auto");
    const [concurrency, setConcurrency] = createSignal("3");
    const [guidance, setGuidance] = createSignal("on");
    const [msg, setMsg] = createSignal("");
    const [msgErr, setMsgErr] = createSignal(false);
    const [saving, setSaving] = createSignal(false);
    // store.refresh 内部吞错——settings() 仍 null 即加载失败（与"还没配置"区分）
    const [loadErr, setLoadErr] = createSignal(false);
    // 本次挂载的 refresh() 结案标志——确保已判别 local/server 形态再挂 ChannelsPanel
    const [ready, setReady] = createSignal(false);
    // 任务完成通知权限态（localStorage 无关——浏览器 Notification 权限；
    // 非 default 态按钮即禁，「开启」只在用户手势里 requestPermission）
    const [notifyPerm, setNotifyPerm] = createSignal<string>(
        typeof Notification === "undefined"
            ? "unsupported"
            : Notification.permission,
    );
    let msgTimer = 0;

    onCleanup(() => window.clearTimeout(msgTimer));

    const load = async () => {
        setLoadErr(false);
        await settingsStore.refresh();
        setReady(true);
        const s = settingsStore.settings();
        if (!s) {
            setLoadErr(true);
            return;
        }
        restore(s);
    };

    const restore = (s: SettingsSnapshot) => {
        setMsg("");
        setTargetLang(s.target_lang ?? "zh-CN");
        setGlossary(s.glossary ?? "");
        setEngine(s.engine ?? "auto");
        setConcurrency(String(s.concurrency ?? 3));
        setGuidance(s.context_guidance === false ? "off" : "on");
    };
    onMount(() => void load());

    /** 成功提示 3s 后自动清 */
    const flash = (text: string) => {
        setMsgErr(false);
        setMsg(text);
        window.clearTimeout(msgTimer);
        msgTimer = window.setTimeout(() => setMsg(""), 3000);
    };

    /** 失败提示常驻到下次操作——错误不该自己溜走 */
    const fail = (text: string) => {
        window.clearTimeout(msgTimer);
        setMsgErr(true);
        setMsg(text);
    };

    const serverLocked = () =>
        !ready() ||
        settingsStore.serverMode() ||
        loadErr() ||
        !settingsStore.settings();

    // 对比服务端已加载快照判断任务策略是否存在未保存更改
    const isDirty = () => {
        const s = settingsStore.settings();
        if (!ready() || !s || serverLocked()) return false;
        return (
            targetLang() !== (s.target_lang ?? "zh-CN") ||
            glossary() !== (s.glossary ?? "") ||
            engine() !== (s.engine ?? "auto") ||
            concurrency() !== String(s.concurrency ?? 3) ||
            guidance() !== (s.context_guidance === false ? "off" : "on")
        );
    };

    const save = async () => {
        // Enter 隐式提交不走 disabled 按钮——saving/serverLocked 门防重入或用默认值覆盖服务端配置
        if (saving() || serverLocked()) return;
        setSaving(true);
        setMsg("");
        const patch: Record<string, unknown> = {
            target_lang: targetLang().trim(),
            glossary: glossary(),
            engine: engine(),
            context_guidance: guidance() === "on",
        };
        // 空串不送——server 侧 int("") 直接 400；夹取口径同 Home 任务选项
        const conc = Number(concurrency());
        if (Number.isFinite(conc) && conc >= 1) {
            patch.concurrency = clampConcurrency(conc);
        }
        try {
            const saved = await settingsStore.save(patch);
            restore(settingsStore.settings() ?? saved);
            flash(t.settings.saved);
        } catch (e) {
            fail(colonJoin(t.settings.saveFailed, errText(e)));
        } finally {
            setSaving(false);
        }
    };

    /** 通知权限请求——须落在点击手势内；旧实现不返 Promise 的走 catch 兜底 */
    const requestNotify = async () => {
        if (typeof Notification === "undefined") {
            setNotifyPerm("unsupported");
            return;
        }
        try {
            setNotifyPerm(await Notification.requestPermission());
        } catch {
            setNotifyPerm(Notification.permission);
        }
    };

    return (
        <main class="settings">
            <h1>{t.settings.title}</h1>
            {/* 渠道是唯一端点/凭据配置面，居首；等 settingsStore.refresh() 判别
                local vs server 形态后再挂载，避免 server 形态直达 #/settings 仍发 403 */}
            <Show when={ready() && !settingsStore.serverMode()}>
                <ChannelsPanel
                    skipInitialLoad={settingsStore.channels() !== null}
                />
            </Show>
            <h2>{t.settings.taskPolicy}</h2>
            <form
                class="settings-form"
                onSubmit={(e) => {
                    e.preventDefault();
                    void save();
                }}
            >
                <Show when={settingsStore.serverMode()}>
                    <p class="settings-readonly" role="status">
                        {t.settings.serverReadonly}
                    </p>
                </Show>
                <Show when={loadErr()}>
                    <p class="form-error" role="alert">
                        {t.settings.loadFailed}{" "}
                        <button
                            type="button"
                            class="btn-ghost"
                            onClick={() => void load()}
                        >
                            {t.home.retry}
                        </button>
                    </p>
                </Show>
                {/* 后端回执 ignored：白名单外字段被静默丢弃——明示防「存了没生效」 */}
                <Show when={settingsStore.settings()?.ignored?.length}>
                    <p class="form-warn" role="status">
                        {t.settings.ignoredWarn.replace(
                            "{names}",
                            listJoin(settingsStore.settings()?.ignored ?? []),
                        )}
                    </p>
                </Show>
                <fieldset
                    class="settings-server-fields"
                    disabled={saving() || serverLocked()}
                >
                    <div class="settings-field">
                        <span>{t.settings.targetLang}</span>
                        <Segmented
                            options={segOptsWithCurrent(
                                TARGET_LANGS,
                                targetLang(),
                            )}
                            value={targetLang()}
                            onChange={setTargetLang}
                            ariaLabel={t.settings.targetLang}
                        />
                    </div>
                    <div class="settings-field">
                        <span>
                            {t.settings.contextGuidance}
                            <em class="muted">
                                {t.settings.contextGuidanceHint}
                            </em>
                        </span>
                        <Segmented
                            options={[
                                { value: "on", label: t.home.optOn },
                                { value: "off", label: t.home.optOff },
                            ]}
                            value={guidance()}
                            onChange={setGuidance}
                            ariaLabel={t.settings.contextGuidance}
                        />
                    </div>
                    <label>
                        <span>
                            {t.settings.glossary}
                            <em class="muted">{t.settings.glossaryHint}</em>
                        </span>
                        <textarea
                            rows={3}
                            value={glossary()}
                            onInput={(e) => setGlossary(e.currentTarget.value)}
                        />
                    </label>
                    <details class="settings-advanced">
                        <summary>
                            {t.settings.advanced}
                            <span class="muted">
                                {engine() === "auto"
                                    ? t.home.engineAuto
                                    : engine()}{" "}
                                · {t.settings.concurrency} {concurrency()}
                            </span>
                        </summary>
                        <div class="settings-field">
                            <span>{t.settings.engine}</span>
                            <Segmented
                                options={segOptsWithCurrent(
                                    ENGINES,
                                    engine(),
                                    (en) =>
                                        en === "auto" ? t.home.engineAuto : en,
                                )}
                                value={engine()}
                                onChange={setEngine}
                                ariaLabel={t.settings.engine}
                            />
                        </div>
                        <label>
                            <span>
                                {t.settings.concurrency}
                                <em class="muted">
                                    {t.settings.concurrencyHint}
                                </em>
                            </span>
                            <input
                                type="number"
                                name="concurrency"
                                min={1}
                                max={16}
                                onInvalid={(e) => {
                                    const details =
                                        e.currentTarget.closest("details");
                                    if (details) details.open = true;
                                }}
                                value={concurrency()}
                                onInput={(e) =>
                                    setConcurrency(e.currentTarget.value)
                                }
                            />
                        </label>
                    </details>
                </fieldset>
                <div class="settings-actions">
                    <button
                        type="submit"
                        class="btn-primary"
                        disabled={saving() || !isDirty()}
                    >
                        {saving() ? t.settings.saving : t.settings.saveDefaults}
                    </button>
                    <Show when={isDirty()}>
                        <button
                            type="button"
                            class="btn-ghost"
                            disabled={saving()}
                            onClick={() => restore(settingsStore.settings()!)}
                        >
                            {t.settings.discard}
                        </button>
                        <span class="settings-dirty" role="status">
                            {t.settings.unsavedChanges}
                        </span>
                    </Show>
                    <Show when={msg() && (msgErr() || !isDirty())}>
                        <span
                            class="form-msg"
                            classList={{ err: msgErr() }}
                            role={msgErr() ? "alert" : "status"}
                        >
                            {msg()}
                        </span>
                    </Show>
                </div>
            </form>
            {/* 本地偏好独立成区：即时写入 localStorage，server 形态下同样可编辑 */}
            <h2>
                {t.settings.readingPrefs}
                <em class="muted">{t.settings.localHint}</em>
            </h2>
            <section
                class="settings-local"
                aria-label={t.settings.readingPrefs}
            >
                {/* 外观=色板即全站主题(ADR-0020 二次追加):纸面+chrome 同源
                    配对,唯一外观轴——不再存在独立的界面亮暗选择 */}
                <label>
                    <span>
                        {t.settings.appearance}
                        <em class="muted">{t.settings.appearanceHint}</em>
                    </span>
                    <select
                        class="tx-select"
                        value={settingsStore.paperTheme()}
                        onChange={(e) =>
                            settingsStore.setPaperTheme(
                                e.currentTarget.value as Parameters<
                                    typeof settingsStore.setPaperTheme
                                >[0],
                            )
                        }
                    >
                        <For each={PAPER_THEME_IDS}>
                            {(id) => (
                                <option value={id}>{PAPER_LABEL[id]}</option>
                            )}
                        </For>
                    </select>
                </label>
                {/* 划词浮条 + 句游标提示（sel-system——localStorage 即时生效，
                    不走后端 settings 通道） */}
                <div class="settings-field">
                    <span>
                        {t.settings.floatbar}
                        <em class="muted">{t.settings.floatbarHint}</em>
                    </span>
                    <Segmented
                        options={[
                            { value: "on", label: t.home.optOn },
                            { value: "off", label: t.home.optOff },
                        ]}
                        value={settingsStore.floatbar() ? "on" : "off"}
                        onChange={(v) => settingsStore.setFloatbar(v === "on")}
                        ariaLabel={t.settings.floatbar}
                    />
                    <em class="muted">{t.settings.cursorHint}</em>
                </div>
                {/* 句级双语对位（sent-align——localStorage 即时生效） */}
                <div class="settings-field">
                    <span>
                        {t.settings.sentAlign}
                        <em class="muted">{t.settings.sentAlignHint}</em>
                    </span>
                    <Segmented
                        options={[
                            { value: "on", label: t.home.optOn },
                            { value: "off", label: t.home.optOff },
                        ]}
                        value={settingsStore.sentAlign() ? "on" : "off"}
                        onChange={(v) => settingsStore.setSentAlign(v === "on")}
                        ariaLabel={t.settings.sentAlign}
                    />
                </div>
                {/* 任务完成通知（notifyDone 闸=document.hidden+permission===
                    granted——本页只做权限请求入口与态显示，无独立开关） */}
                <div class="settings-field">
                    <span>
                        {t.settings.notify}
                        <em class="muted">{t.settings.notifyHint}</em>
                    </span>
                    <button
                        type="button"
                        class="btn-ghost"
                        disabled={notifyPerm() !== "default"}
                        onClick={() => void requestNotify()}
                    >
                        {notifyPerm() === "granted"
                            ? t.settings.notifyOn
                            : notifyPerm() === "default"
                              ? t.settings.notifyEnable
                              : t.settings.notifyDenied}
                    </button>
                </div>
                <div class="settings-field">
                    <span>{t.settings.lang}</span>
                    <Segmented
                        options={[
                            { value: "auto", label: t.settings.langAuto },
                            { value: "zh", label: t.settings.langZh },
                            { value: "en", label: t.settings.langEn },
                        ]}
                        value={langChoice()}
                        onChange={(v) => setLang(v as LangChoice)}
                        ariaLabel={t.settings.lang}
                    />
                </div>
            </section>
        </main>
    );
}
