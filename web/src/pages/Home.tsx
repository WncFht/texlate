// 首页提供 arXiv 输入、文件上传和翻译选项，附进行中任务和最近译本的入口。
// 结构（reader/chrome/taskActions 同例）：编排逻辑全在 home/ 簇工厂（options/
// search/upload/submit/health/dropzone），渲染片段在同簇组件——
// 本页只留表单态、布局 JSX 与装配。

import {
    createEffect,
    createMemo,
    createSignal,
    onCleanup,
    onMount,
    Show,
} from "solid-js";
import type { TranslateResponse } from "../api/client";
import { editionsOf } from "../library";
import ModelPicker from "../home/ModelPicker";
import Versions from "../home/Versions";
import Icon from "../components/Icon";
import Link from "../components/Link";
import { hrefOf, navigate } from "../router";
import ActiveLine from "../home/ActiveLine";
import ResumeReading from "../home/ResumeReading";
import HealthLine from "../home/HealthLine";
import OptionsForm from "../home/OptionsForm";
import SuggestList from "../home/SuggestList";
import UploadBar from "../home/UploadBar";
import { createHomeDropzone } from "../home/dropzone";
import { createHomeHealth } from "../home/health";
import { createHomeOptions } from "../home/options";
import { createHomeSubmit } from "../home/submit";
import { createHomeSuggest, parseArxivId } from "../home/search";
import { createHomeUpload, UPLOAD_EXTS } from "../home/upload";
import { t } from "../i18n";
import { settingsStore } from "../stores/settings";
import { taskStore } from "../stores/tasks";

/** accept 属性与 precheckUpload 的 UPLOAD_EXT 校验正则同由 upload.ts 的
    UPLOAD_EXTS 派生（单一事实源）；i18n t.home.formats 展示文案（zh.ts）
    是剩余的手同步点 */
const UPLOAD_ACCEPT = UPLOAD_EXTS.map((e) => `.${e}`).join(",");

export default function Home(props: {
    /** #/arxiv/{id} 深链——预填输入框 + 聚焦翻译钮，不自动提交 */
    arxivId?: string;
}) {
    // 表单共享态：busy 是 submit/upload 互斥门，error/idBad 是输入行反馈；
    // authErr 是 401/auth_required 的结构化错误面（内联 key 输入 + 设置链）
    const [arxivId, setArxivId] = createSignal("");
    const [busy, setBusy] = createSignal(false);
    const [error, setError] = createSignal("");
    const [authErr, setAuthErr] = createSignal<string | null>(null);
    // id 解析失败态：aria-invalid 只标格式错，服务端错误不占位
    const [idBad, setIdBad] = createSignal(false);
    let fileInput!: HTMLInputElement;
    // 在飞请求不随卸载取消（幂等键保证服务端只收一单）——但落地后不得再
    // openRes 劫持用户已切走的路由；alive 守一切提交后副作用
    let alive = true;
    onCleanup(() => {
        alive = false;
    });

    const opts = createHomeOptions();
    const parsedId = createMemo(() => parseArxivId(arxivId()));
    const versions = createMemo(() =>
        editionsOf(taskStore.state.tasks, parsedId()),
    );
    // 另译只对明确勾选的论文有效，切换论文或深链后恢复默认。
    let freshId: string | null = null;
    createEffect(() => {
        const id = parsedId();
        if (freshId && id !== freshId) {
            freshId = null;
            if (opts.optPrefer() === "fresh") opts.setOptPrefer("");
        }
    });
    const needsChoice = () => versions().length > 0 && !opts.optPrefer();
    const sg = createHomeSuggest({
        alive: () => alive,
        // 回填的是合法 id——残留格式错态随回填即消（同 onIdInput 口径），
        // 否则有效输入仍挂 aria-invalid + 旧错文案
        fillId: (v) => {
            setArxivId(v);
            if (idBad()) {
                setIdBad(false);
                setError("");
            }
        },
    });
    const open = (taskId: string) =>
        navigate(hrefOf({ page: "reader", taskId }));
    // 202 落地：统一进入 #/reader/:id（终态无正文自动落产物下载面板）
    const openRes = (res: Pick<TranslateResponse, "task_id">) =>
        open(res.task_id);
    const sub = createHomeSubmit({
        id: arxivId,
        busy,
        setBusy,
        setError,
        setAuthErr,
        markIdBad: () => setIdBad(true),
        alive: () => alive,
        options: opts,
        onResult: openRes,
        onExisting: open,
    });
    // 拖放、选文件与内联重试都绕过浏览器的 required 校验。
    const modelValid = () => {
        if (!opts.custom() || opts.optModel().trim()) return true;
        setError(t.home.customModel);
        return false;
    };
    const submit = () => {
        if (!needsChoice() && modelValid()) void sub.run();
    };
    const up = createHomeUpload({
        busy,
        setBusy,
        setError,
        setAuthErr,
        alive: () => alive,
        options: opts,
        onResult: openRes,
        onBatchDone: () => void taskStore.refresh(),
    });
    const hh = createHomeHealth();
    const dz = createHomeDropzone({
        busy,
        onBusyDrop: () => setError(t.home.dropBusy),
        onFiles: (files) => {
            if (modelValid()) void up.uploadBatch(files);
        },
    });

    const onIdInput = (v: string) => {
        setArxivId(v);
        // 格式错提示随编辑即消——用户在改，错误就不该挂着
        if (idBad()) {
            setIdBad(false);
            setError("");
        }
        sg.feed(v);
    };

    onMount(() => {
        void taskStore.ensureFresh();
        if (!settingsStore.loaded()) void settingsStore.refresh();
        hh.ensure();
    });
    onCleanup(() => {
        hh.dispose();
        sg.cancel();
    });

    // #/arxiv/{id} 深链：预填输入框 + 聚焦翻译钮待用户拍板——分享链接落到
    // 别人浏览器不该白烧任务。lastDeep 记已消费的值防同值重聚焦；
    // 清空（离开深链）复位，回到同 id 可再预填
    let submitBtn!: HTMLButtonElement;
    let lastDeep: string | undefined;
    createEffect(() => {
        const a = props.arxivId;
        if (!a) {
            lastDeep = undefined;
            return;
        }
        if (a === lastDeep) return;
        lastDeep = a;
        setArxivId(a);
        submitBtn?.focus();
    });

    return (
        <main
            class="home"
            classList={{ "drop-on": dz.dragOn() }}
            onDragEnter={dz.onDragEnter}
            onDragOver={dz.onDragOver}
            onDragLeave={dz.onDragLeave}
            onDrop={dz.onDrop}
        >
            <section class="hero">
                <h1 class="screen-reader">{t.home.heading}</h1>
                <form
                    class="arxiv-form"
                    onSubmit={(e) => {
                        e.preventDefault();
                        submit();
                    }}
                >
                    <button
                        type="button"
                        class="drop-surface btn-ghost"
                        disabled={busy()}
                        onClick={() => fileInput.click()}
                        aria-label={t.home.upload}
                    >
                        <span class="drop-art" aria-hidden="true">
                            <span class="art-sheet">A</span>
                            <span class="art-sheet">文</span>
                            <span class="art-icon">
                                <Icon name="upload" size={16} />
                            </span>
                        </span>
                        <strong>
                            {up.uploading()
                                ? t.home.uploading
                                : dz.dragOn()
                                  ? t.workspace.release
                                  : t.workspace.upload}
                        </strong>
                        <span>{t.workspace.formats}</span>
                    </button>
                    <div class="input-divider">{t.workspace.or}</div>
                    <label class="screen-reader" for="home-id">
                        {t.home.paperInput}
                    </label>
                    <div class="arxiv-row">
                        <div class="arxiv-field">
                            <Icon
                                name="link"
                                size={19}
                                class="arxiv-link-icon"
                            />
                            <input
                                class="arxiv-input"
                                id="home-id"
                                placeholder={t.home.arxivPlaceholder}
                                aria-label={t.home.arxivLabel}
                                aria-invalid={idBad()}
                                role="combobox"
                                aria-autocomplete="list"
                                aria-expanded={sg.hits() !== null}
                                aria-controls="ax-suggest"
                                aria-activedescendant={
                                    sg.activeHit() >= 0
                                        ? `ax-sug-${sg.activeHit()}`
                                        : undefined
                                }
                                autocapitalize="off"
                                value={arxivId()}
                                onInput={(e) =>
                                    onIdInput(e.currentTarget.value)
                                }
                                onBlur={sg.close}
                                onKeyDown={sg.onSuggestKey}
                                spellcheck={false}
                            />
                            <SuggestList sg={sg} />
                        </div>
                        <button
                            type="submit"
                            class="btn-primary"
                            disabled={busy() || needsChoice()}
                            ref={(el) => (submitBtn = el)}
                        >
                            {busy() && !up.uploading()
                                ? t.home.submitting
                                : opts.optPrefer() === "fresh"
                                  ? t.home.freshSubmit
                                  : t.home.translate}
                        </button>
                    </div>
                    <Show when={versions().length > 0}>
                        <Versions
                            tasks={versions()}
                            busy={busy()}
                            fresh={opts.optPrefer() === "fresh"}
                            setFresh={(on) => {
                                freshId = on ? parsedId() : null;
                                opts.setOptPrefer(on ? "fresh" : "");
                            }}
                        />
                    </Show>
                    <div class="translation-bar">
                        <ModelPicker opts={opts} busy={busy()} />
                        <OptionsForm opts={opts} />
                    </div>
                    <input
                        ref={(el) => (fileInput = el)}
                        type="file"
                        hidden
                        multiple
                        accept={UPLOAD_ACCEPT}
                        onChange={(e) => {
                            const files = [...(e.currentTarget.files ?? [])];
                            if (files.length && modelValid())
                                void up.uploadBatch(files);
                            e.currentTarget.value = "";
                        }}
                    />
                </form>
                <Show when={error()}>
                    <p class="form-error" role="alert">
                        {error()}
                    </p>
                </Show>
                {/* 401/auth_required：内联 key 输入（写 opts.optKey，下次
                    提交随 byok 透传）+ 设置页链——复用 ResultBody 模式（M1） */}
                <Show when={authErr()}>
                    {(msg) => (
                        <div class="form-error" role="alert">
                            <p>{msg()}</p>
                            <form
                                class="auth-inline"
                                onSubmit={(e) => {
                                    e.preventDefault();
                                    submit();
                                }}
                            >
                                <input
                                    type="password"
                                    class="auth-key-input"
                                    placeholder={t.reader.authKeyPlaceholder}
                                    aria-label={t.reader.authKeyPlaceholder}
                                    value={opts.optKey()}
                                    onInput={(e) =>
                                        opts.setOptKey(e.currentTarget.value)
                                    }
                                />
                                <button
                                    type="submit"
                                    class="btn-ghost"
                                    disabled={busy()}
                                >
                                    {t.home.retry}
                                </button>
                                <Show when={!settingsStore.serverMode()}>
                                    <Link to={{ page: "settings" }}>
                                        {t.home.goSettings}
                                    </Link>
                                </Show>
                            </form>
                        </div>
                    )}
                </Show>
                {/* 渠道路由无可生效渠道且用户未填 BYOK 时的软提示——不禁钮：
                    hasCredential()=undefined（未加载/server 形态）不闸，
                    auth 失败才落上面的富错误面 */}
                <Show
                    when={
                        settingsStore.hasCredential() === false &&
                        !opts.optKey().trim() &&
                        !authErr()
                    }
                >
                    <p class="home-nokey">
                        <Link to={{ page: "settings" }}>
                            {t.home.noKeyHint}
                        </Link>
                    </p>
                </Show>
                <UploadBar
                    uploading={up.uploading}
                    upPct={up.upPct}
                    batchLabel={up.batchLabel}
                />
            </section>
            <ActiveLine />
            <Show when={!arxivId().trim()}>
                <ResumeReading />
            </Show>
            <footer class="home-footer">
                <HealthLine hh={hh} />
                <Link to={{ page: "settings" }}>
                    {t.home.configure}
                    <Icon name="chevronRight" size={14} />
                </Link>
            </footer>
        </main>
    );
}
