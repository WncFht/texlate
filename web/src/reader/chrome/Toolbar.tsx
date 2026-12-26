// 阅读器顶栏：三模式 Segmented + 同步开关 + 缩放 + 页码 + 外观 + 下载菜单 + 重试/取消。
// 桌面端与移动端 ⋯ 溢出菜单共用同一组数据驱动的动作与控件渲染器，避免双份漂移。

import {
    createEffect,
    createSignal,
    For,
    onCleanup,
    onMount,
    Show,
    untrack,
} from "solid-js";
import Link from "../../components/Link";
import Segmented from "../../components/Segmented";
import { goBack, setImmersive } from "../../router";
import { settingsStore } from "../../stores/settings";
import { taskStore } from "../../stores/tasks";
import { PAPER_LABEL, PAPER_THEME_IDS } from "../../theme/palette";
import {
    bindMenuDismiss,
    menuRoving,
    menuTriggerKey,
} from "../../components/menuNav";
import type { FileKind, TaskStatus } from "../../api/client";
import { isTerminal } from "../../api/client";
import { t } from "../../i18n";

export type Mode = "original" | "translated" | "split" | "guide";

export interface DownloadItem {
    kind: FileKind;
    label: string;
    url: string;
}

interface Props {
    title: string;
    status?: TaskStatus;
    mode: Mode;
    syncing: boolean;
    zoom: string;
    page: number;
    numPages: number;
    downloads: DownloadItem[];
    arxivId?: string;
    pageUnit?: string;
    onMode(m: Mode): void;
    onSync(on: boolean): void;
    onZoom(z: string): void;
    onGotoPage(n: number): void;
    onSwap(): void;
    onRetry(): void;
    onCancel(): void;
    onHelp?(): void;
    onShare?(): void;
    shareOpen?: boolean;
    shareBtnRef?(el: HTMLButtonElement): void;
    onStats?(): void;
    statsOpen?: boolean;
    statsPill?: string;
    statsBtnRef?(el: HTMLButtonElement): void;
    onRefs?(): void;
    refsTotal?: number;
    refsCount?: number;
}

const ZOOMS = [
    "page-fit",
    "page-width",
    "auto",
    "50%",
    "75%",
    "100%",
    "125%",
    "150%",
    "200%",
] as const;

const ZOOM_LABEL: Record<string, string> = {
    "page-fit": t.reader.zoomFit,
    "page-width": t.reader.zoomWidth,
    auto: t.reader.zoomAuto,
};

const SELECT_NAV_KEYS = new Set([
    "ArrowDown",
    "ArrowUp",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
]);

function stopMenuSelectNav(e: KeyboardEvent) {
    if (SELECT_NAV_KEYS.has(e.key)) e.stopPropagation();
}

export default function Toolbar(props: Props) {
    // 仅阅读器工作区顶栏挂载期间进入沉浸态，隐藏全站 .topnav
    onMount(() => setImmersive(true));
    onCleanup(() => setImmersive(false));

    const [menuOpen, setMenuOpen] = createSignal(false);
    const [moreOpen, setMoreOpen] = createSignal(false);
    const [draft, setDraft] = createSignal(untrack(() => String(props.page)));
    const [editing, setEditing] = createSignal(false);
    let menuWrap!: HTMLDivElement;
    let menuBtn: HTMLButtonElement | undefined;
    let moreWrap!: HTMLDivElement;
    let moreBtn: HTMLButtonElement | undefined;

    createEffect(() => {
        const p = props.page;
        if (!editing()) setDraft(String(p));
    });

    const commitPage = () => {
        const n = Number(draft());
        if (
            Number.isInteger(n) &&
            n >= 1 &&
            (!props.numPages || n <= props.numPages)
        ) {
            if (n !== props.page) props.onGotoPage(n);
        } else {
            setDraft(String(props.page));
        }
    };

    bindMenuDismiss({
        open: menuOpen,
        close: () => setMenuOpen(false),
        wrap: () => menuWrap,
        trigger: () => menuBtn,
    });
    bindMenuDismiss({
        open: moreOpen,
        close: () => setMoreOpen(false),
        wrap: () => moreWrap,
        trigger: () => moreBtn,
    });

    const segOpts = (): { value: Mode; label: string }[] => {
        const o: { value: Mode; label: string }[] = [
            { value: "original", label: t.reader.original },
            { value: "translated", label: t.reader.translated },
            { value: "split", label: t.reader.split },
        ];
        if (props.arxivId) o.push({ value: "guide", label: t.reader.guide });
        return o;
    };

    const showRefs = () => Boolean(props.onRefs && (props.refsTotal ?? 0) > 0);
    const closeMore = () => setMoreOpen(false);

    const renderThemeSelect = (inMenu: boolean) => (
        <select
            class={
                inMenu
                    ? "tb-select tx-select"
                    : "tb-select tb-opt tx-select"
            }
            role={inMenu ? "menuitem" : undefined}
            tabIndex={inMenu ? -1 : undefined}
            value={settingsStore.paperTheme()}
            onChange={(e) =>
                settingsStore.setPaperTheme(
                    e.currentTarget.value as Parameters<
                        typeof settingsStore.setPaperTheme
                    >[0],
                )
            }
            onKeyDown={inMenu ? stopMenuSelectNav : undefined}
            aria-label={inMenu ? undefined : t.reader.appearance}
            title={inMenu ? undefined : t.reader.appearance}
        >
            <For each={PAPER_THEME_IDS}>
                {(id) => <option value={id}>{PAPER_LABEL[id]}</option>}
            </For>
        </select>
    );

    const renderZoomSelect = (inMenu: boolean) => (
        <select
            class={
                inMenu
                    ? "tb-select tx-select"
                    : "tb-select tb-opt tx-select"
            }
            role={inMenu ? "menuitem" : undefined}
            tabIndex={inMenu ? -1 : undefined}
            value={props.zoom}
            onChange={(e) => props.onZoom(e.currentTarget.value)}
            onKeyDown={inMenu ? stopMenuSelectNav : undefined}
            aria-label={inMenu ? undefined : t.reader.zoom}
        >
            <For each={ZOOMS}>
                {(z) => <option value={z}>{ZOOM_LABEL[z] ?? z}</option>}
            </For>
        </select>
    );

    const splitControls = () => [
        {
            key: "sync",
            label: `⇅ ${t.reader.sync}`,
            title: t.reader.sync,
            active: () => props.syncing,
            run: () => props.onSync(!props.syncing),
        },
        {
            key: "swap",
            label: `⇄ ${t.reader.swap}`,
            title: t.reader.swap,
            active: () => false,
            run: () => props.onSwap(),
        },
    ];

    return (
        <header class="reader-toolbar">
            <button
                type="button"
                class="tb-btn"
                onClick={goBack}
                title={t.reader.back}
            >
                ← {t.reader.back}
            </button>
            <Link class="tb-btn" to={{ page: "tasks" }} title={t.nav.tasks}>
                {t.nav.tasks}
                <Show when={taskStore.activeCount() > 0}>
                    <span class="nav-badge">{taskStore.activeCount()}</span>
                </Show>
            </Link>
            <Show when={showRefs()}>
                <button
                    type="button"
                    class="tb-btn tb-opt"
                    onClick={() => props.onRefs?.()}
                    title={t.citeTran.panelTitle}
                >
                    {t.citeTran.refs}
                    <Show when={(props.refsCount ?? 0) > 0}>
                        <span class="nav-badge">{props.refsCount}</span>
                    </Show>
                </button>
            </Show>
            <span class="tb-title" title={props.title}>
                {props.title}
            </span>

            {/* ≤640px 溢出菜单：复用同一组控件渲染器与动作描述 */}
            <div
                class="tb-menu-wrap tb-more-wrap"
                ref={(el) => (moreWrap = el)}
            >
                <button
                    type="button"
                    class="tb-btn"
                    ref={(el) => (moreBtn = el)}
                    aria-haspopup="menu"
                    aria-expanded={moreOpen()}
                    aria-label={t.reader.more}
                    title={t.reader.more}
                    onClick={() => setMoreOpen((v) => !v)}
                    onKeyDown={(e) =>
                        menuTriggerKey(
                            e,
                            () => setMoreOpen(true),
                            () => moreWrap,
                        )
                    }
                >
                    ⋯
                </button>
                <Show when={moreOpen()}>
                    <div
                        class="tb-menu"
                        role="menu"
                        onKeyDown={(e) => menuRoving(e, closeMore)}
                    >
                        <Link
                            role="menuitem"
                            tabIndex={-1}
                            to={{ page: "tasks" }}
                            onNavigate={closeMore}
                        >
                            {t.nav.tasks}
                            <Show when={taskStore.activeCount() > 0}>
                                <span class="nav-badge">
                                    {taskStore.activeCount()}
                                </span>
                            </Show>
                        </Link>
                        <Show when={showRefs()}>
                            <button
                                type="button"
                                role="menuitem"
                                tabIndex={-1}
                                onClick={() => {
                                    props.onRefs?.();
                                    closeMore();
                                }}
                            >
                                {t.citeTran.refs}
                                <Show when={(props.refsCount ?? 0) > 0}>
                                    <span class="nav-badge">
                                        {props.refsCount}
                                    </span>
                                </Show>
                            </button>
                        </Show>
                        <div class="tb-menu-sep" />
                        <Show when={props.mode === "split"}>
                            <For each={splitControls()}>
                                {(c) => (
                                    <button
                                        type="button"
                                        role="menuitem"
                                        tabIndex={-1}
                                        classList={{ on: c.active() }}
                                        onClick={() => {
                                            c.run();
                                            closeMore();
                                        }}
                                    >
                                        {c.label}
                                    </button>
                                )}
                            </For>
                        </Show>
                        <label class="tb-menu-row">
                            {t.reader.appearance}
                            {renderThemeSelect(true)}
                        </label>
                        <label class="tb-menu-row">
                            {t.reader.zoom}
                            {renderZoomSelect(true)}
                        </label>
                        <Show when={props.arxivId}>
                            {(id) => (
                                <a
                                    role="menuitem"
                                    tabIndex={-1}
                                    href={`https://arxiv.org/abs/${id()}`}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    onClick={() =>
                                        window.setTimeout(closeMore, 0)
                                    }
                                >
                                    arXiv ↗
                                </a>
                            )}
                        </Show>
                        <Show when={props.onStats}>
                            <button
                                type="button"
                                role="menuitem"
                                tabIndex={-1}
                                onClick={() => {
                                    props.onStats?.();
                                    closeMore();
                                }}
                            >
                                ⓘ {t.reader.statsBtn}
                            </button>
                        </Show>
                        <Show when={props.onShare}>
                            <button
                                type="button"
                                role="menuitem"
                                tabIndex={-1}
                                onClick={() => {
                                    props.onShare?.();
                                    closeMore();
                                }}
                            >
                                ⇧ {t.reader.share}
                            </button>
                        </Show>
                        <Show when={props.downloads.length > 0}>
                            <div class="tb-menu-sep" />
                            <For each={props.downloads}>
                                {(d) => (
                                    <a
                                        href={d.url}
                                        download=""
                                        role="menuitem"
                                        tabIndex={-1}
                                        onClick={() =>
                                            window.setTimeout(closeMore, 0)
                                        }
                                    >
                                        {d.label}
                                    </a>
                                )}
                            </For>
                        </Show>
                        <div class="tb-menu-sep" />
                        <button
                            type="button"
                            role="menuitem"
                            tabIndex={-1}
                            onClick={() => {
                                props.onHelp?.();
                                closeMore();
                            }}
                        >
                            ? {t.reader.helpTitle}
                        </button>
                    </div>
                </Show>
            </div>

            <Show when={props.arxivId}>
                {(id) => (
                    <a
                        class="tb-btn tb-opt"
                        href={`https://arxiv.org/abs/${id()}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        title={t.reader.arxivLink}
                        aria-label={t.reader.arxivLink}
                    >
                        arXiv ↗
                    </a>
                )}
            </Show>

            <Segmented
                ariaLabel={t.reader.mode}
                options={segOpts()}
                value={props.mode}
                onChange={(m) => props.onMode(m)}
            />

            <Show when={props.mode === "split"}>
                <For each={splitControls()}>
                    {(c) => (
                        <button
                            type="button"
                            class="tb-btn tb-opt"
                            classList={{ on: c.active() }}
                            onClick={() => c.run()}
                            title={c.title}
                        >
                            {c.label}
                        </button>
                    )}
                </For>
            </Show>

            {renderZoomSelect(false)}

            <span class="tb-page">
                <input
                    type="number"
                    min={1}
                    max={props.numPages}
                    value={draft()}
                    onInput={(e) => setDraft(e.currentTarget.value)}
                    onFocus={() => setEditing(true)}
                    onKeyDown={(e) => {
                        if (e.key === "Enter") {
                            commitPage();
                            e.currentTarget.blur();
                        } else if (e.key === "Escape") {
                            setDraft(String(props.page));
                            e.currentTarget.blur();
                        }
                    }}
                    onBlur={() => {
                        commitPage();
                        setEditing(false);
                    }}
                    aria-label={props.pageUnit ?? t.reader.page}
                />
                / {props.numPages || "—"}
            </span>

            <span class="tb-spacer" />

            <Show when={props.status && !isTerminal(props.status)}>
                <button
                    type="button"
                    class="tb-btn"
                    onClick={() => props.onCancel()}
                >
                    {t.reader.cancel}
                </button>
            </Show>
            <Show
                when={
                    props.status &&
                    isTerminal(props.status) &&
                    props.status !== "done"
                }
            >
                <button
                    type="button"
                    class="tb-btn"
                    onClick={() => props.onRetry()}
                >
                    {t.reader.retry}
                </button>
            </Show>

            <Show when={props.onStats}>
                <button
                    type="button"
                    class="tb-btn tb-opt tb-stats"
                    classList={{ on: !!props.statsOpen }}
                    ref={(el) => props.statsBtnRef?.(el)}
                    aria-haspopup="dialog"
                    aria-expanded={!!props.statsOpen}
                    title={t.reader.statsBtn}
                    onClick={() => props.onStats?.()}
                >
                    {props.statsPill || t.reader.statsBtn}
                </button>
            </Show>

            <Show when={props.onShare}>
                <button
                    type="button"
                    class="tb-btn tb-opt tb-share"
                    ref={(el) => props.shareBtnRef?.(el)}
                    aria-haspopup="dialog"
                    aria-expanded={!!props.shareOpen}
                    title={t.reader.shareBtnTip}
                    onClick={() => props.onShare?.()}
                >
                    ⇧ {t.reader.share}
                </button>
            </Show>

            {renderThemeSelect(false)}

            <button
                type="button"
                class="tb-btn tb-opt"
                title={t.reader.helpTitle}
                aria-label={t.reader.helpTitle}
                onClick={() => props.onHelp?.()}
            >
                ?
            </button>

            <div class="tb-menu-wrap tb-opt" ref={(el) => (menuWrap = el)}>
                <button
                    type="button"
                    class="tb-btn"
                    ref={(el) => (menuBtn = el)}
                    aria-haspopup="menu"
                    aria-expanded={menuOpen()}
                    disabled={props.downloads.length === 0}
                    onClick={() => setMenuOpen((v) => !v)}
                    onKeyDown={(e) =>
                        menuTriggerKey(
                            e,
                            () => setMenuOpen(true),
                            () => menuWrap,
                        )
                    }
                >
                    ⬇ {t.reader.download}
                </button>
                <Show when={menuOpen()}>
                    <div
                        class="tb-menu"
                        role="menu"
                        onKeyDown={(e) =>
                            menuRoving(e, () => setMenuOpen(false))
                        }
                    >
                        <For each={props.downloads}>
                            {(d) => (
                                <a
                                    href={d.url}
                                    download=""
                                    role="menuitem"
                                    tabIndex={-1}
                                    onClick={() =>
                                        window.setTimeout(
                                            () => setMenuOpen(false),
                                            0,
                                        )
                                    }
                                >
                                    {d.label}
                                </a>
                            )}
                        </For>
                    </div>
                </Show>
            </div>
        </header>
    );
}
