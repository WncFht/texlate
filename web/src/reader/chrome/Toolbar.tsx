// 阅读器顶栏：三模式 Segmented + 同步开关 + 缩放 + 页码 + 外观 + 下载菜单 + 重试/取消。
// 桌面端与移动端 ⋯ 溢出菜单共用同一组数据驱动的动作与控件渲染器，避免双份漂移。

import {
    createEffect,
    createMemo,
    createSignal,
    For,
    onCleanup,
    onMount,
    Show,
    untrack,
} from "solid-js";
import Icon from "../../components/Icon";
import Link from "../../components/Link";
import Segmented from "../../components/Segmented";
import { editionInfo, editionLabel, editionsOf } from "../../library";
import { goBack, navigate, setImmersive } from "../../router";

import { taskStore } from "../../stores/tasks";
import PaperPicker from "../../components/PaperPicker";
import Dialog from "../../components/Dialog";
import { paperName } from "../../theme/catalog";
import { paperTheme } from "../../theme/preferences";
import { currentPdfTheme, readerPalette } from "../../theme/palette";
import {
    bindMenuDismiss,
    menuRoving,
    menuTriggerKey,
} from "../../components/menuNav";
import type { FileKind, TaskStatus } from "../../api/client";
import { isTerminal } from "../../api/client";
import { t } from "../../i18n";
import { ZOOM_STEPS } from "../logic/pinchZoom";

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
    taskId?: string;
    fromTitle?: string;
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
    onToggleOutline?(): void;
    outlineOpen?: boolean;
    outlineBtnRef?(el: HTMLButtonElement): void;
    onOpenDownloads?(): void;
    onMenuDismissed?(): void;
}

const ZOOMS = [
    "page-fit",
    "page-width",
    "auto",
    ...ZOOM_STEPS.map((s) => `${s}%`),
] as const;

const ZOOM_SET: ReadonlySet<string> = new Set(ZOOMS);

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

export function ZoomSelect(props: {
    zoom: string;
    inMenu?: boolean;
    onZoom(z: string): void;
}) {
    let selEl: HTMLSelectElement | undefined;
    // SolidJS createEffect 在所有 renderEffect（含 <Show> 与 <option value>）提交后执行，
    // 保证任意连续自定义百分比（如 137% → 152% → page-width）都不会被浏览器重置为空白。
    createEffect(() => {
        const z = props.zoom;
        if (selEl) selEl.value = z;
    });
    return (
        <select
            ref={(el) => (selEl = el)}
            class={
                props.inMenu
                    ? "tb-select tx-select"
                    : "tb-select tb-opt tx-select"
            }
            role={props.inMenu ? "menuitem" : undefined}
            tabIndex={props.inMenu ? -1 : undefined}
            onChange={(e) => props.onZoom(e.currentTarget.value)}
            onKeyDown={props.inMenu ? stopMenuSelectNav : undefined}
            aria-label={props.inMenu ? undefined : t.reader.zoom}
        >
            <Show when={!ZOOM_SET.has(props.zoom)}>
                <option value={props.zoom} hidden>
                    {props.zoom}
                </option>
            </Show>
            <For each={ZOOMS}>
                {(z) => <option value={z}>{ZOOM_LABEL[z] ?? z}</option>}
            </For>
        </select>
    );
}

export default function Toolbar(props: Props) {
    // 仅阅读器工作区顶栏挂载期间进入沉浸态，隐藏全站 .topnav
    onMount(() => setImmersive(true));
    onCleanup(() => setImmersive(false));

    const editions = createMemo(() =>
        props.taskId && props.arxivId
            ? editionsOf(taskStore.tasks(), props.arxivId)
            : [],
    );
    let editionSel: HTMLSelectElement | undefined;
    createEffect(() => {
        const id = props.taskId;
        editions();
        if (editionSel && id) editionSel.value = id;
    });
    const [menuOpen, setMenuOpen] = createSignal(false);
    const [moreOpen, setMoreOpen] = createSignal(false);
    const [paperOpen, setPaperOpen] = createSignal(false);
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
        close: (ev) => {
            setMenuOpen(false);
            if (ev) props.onMenuDismissed?.();
        },
        wrap: () => menuWrap,
        trigger: () => menuBtn,
    });
    bindMenuDismiss({
        open: moreOpen,
        close: (ev) => {
            setMoreOpen(false);
            if (ev) props.onMenuDismissed?.();
        },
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
    const hasNarrowControls = () =>
        props.mode !== "guide" ||
        Boolean(props.onStats) ||
        Boolean(props.onShare);
    const closeMore = () => setMoreOpen(false);
    let closeTimer = 0;
    const scheduleClose = (fn: () => void) => {
        window.clearTimeout(closeTimer);
        closeTimer = window.setTimeout(fn, 0);
    };
    onCleanup(() => window.clearTimeout(closeTimer));

    const splitControls = () => [
        {
            key: "sync",
            icon: "sync" as const,
            title: t.reader.sync,
            active: () => props.syncing,
            run: () => props.onSync(!props.syncing),
        },
        {
            key: "swap",
            icon: "swap" as const,
            title: t.reader.swap,
            active: () => false,
            run: () => props.onSwap(),
        },
    ];

    const stepPage = (delta: number) => {
        const target = props.page + delta;
        const max = props.numPages > 0 ? props.numPages : target;
        const clamped = Math.max(1, Math.min(max, target));
        if (clamped !== props.page) props.onGotoPage(clamped);
    };

    return (
        <header class="reader-toolbar">
            {/* 左区：返回 + 截断标题 */}
            <div class="tb-zone tb-left">
                <button
                    type="button"
                    class="tb-btn"
                    classList={{ "tb-icon-btn": !props.fromTitle }}
                    onClick={goBack}
                    title={
                        props.fromTitle
                            ? `${t.reader.back} · ${props.fromTitle}`
                            : t.reader.back
                    }
                    aria-label={
                        props.fromTitle
                            ? `${t.reader.back} · ${props.fromTitle}`
                            : t.reader.back
                    }
                >
                    <Icon name="arrowLeft" size={14} />
                    <Show when={props.fromTitle}>
                        {(ft) => (
                            <span>
                                {ft().length > 18
                                    ? `${ft().slice(0, 18)}…`
                                    : ft()}
                            </span>
                        )}
                    </Show>
                </button>
                <Show when={props.onToggleOutline}>
                    <button
                        type="button"
                        class="tb-btn tb-icon-btn tb-outline-btn"
                        classList={{ on: !!props.outlineOpen }}
                        ref={(el) => props.outlineBtnRef?.(el)}
                        onClick={() => props.onToggleOutline?.()}
                        title={t.pane.outline}
                        aria-label={t.pane.outline}
                        aria-pressed={!!props.outlineOpen}
                    >
                        <Icon name="list" size={14} />
                    </button>
                </Show>
                <Show
                    when={
                        editions().length > 1 &&
                        editions().some((row) => row.task_id === props.taskId)
                    }
                >
                    <select
                        ref={(el) => (editionSel = el)}
                        class="tb-select tb-editions"
                        value={props.taskId}
                        aria-label={t.home.switchEdition}
                        title={t.home.switchEdition}
                        onChange={(event) => {
                            navigate(
                                {
                                    page: "reader",
                                    taskId: event.currentTarget.value,
                                },
                                { replace: true },
                            );
                        }}
                    >
                        <For each={editions()}>
                            {(row) => (
                                <option
                                    value={row.task_id}
                                    selected={props.taskId === row.task_id}
                                    title={editionInfo(row)}
                                >
                                    {editionLabel(row)}
                                </option>
                            )}
                        </For>
                    </select>
                </Show>
                <span class="tb-title" title={props.title}>
                    {props.title}
                </span>
            </div>

            {/* 中区：模式 Segmented + 分栏图标动作 */}
            <div class="tb-zone tb-center">
                <Segmented
                    ariaLabel={t.reader.mode}
                    options={segOpts()}
                    value={props.mode}
                    onChange={(m) => props.onMode(m)}
                />
                <Show when={props.mode === "split"}>
                    <span class="tb-sep tb-opt" aria-hidden="true" />
                    <For each={splitControls()}>
                        {(c) => (
                            <button
                                type="button"
                                class="tb-btn tb-icon-btn tb-opt"
                                classList={{ on: c.active() }}
                                onClick={() => c.run()}
                                title={c.title}
                                aria-label={c.title}
                                aria-pressed={
                                    c.key === "sync" ? c.active() : undefined
                                }
                            >
                                <Icon name={c.icon} size={14} />
                            </button>
                        )}
                    </For>
                </Show>
            </div>

            {/* 右区：翻页步进 + 缩放 + 统计 + 分享 + 下载 + ⋯ 溢出菜单 */}
            <div class="tb-zone tb-right">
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

                <Show when={props.mode !== "guide"}>
                    <span class="tb-page">
                        <button
                            type="button"
                            class="tb-btn tb-page-btn"
                            disabled={props.page <= 1}
                            title={t.reader.prevPage}
                            aria-label={t.reader.prevPage}
                            onClick={() => stepPage(-1)}
                        >
                            <Icon name="chevronLeft" size={14} />
                        </button>
                        <input
                            type="number"
                            min={1}
                            max={
                                props.numPages > 0 ? props.numPages : undefined
                            }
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
                        <span class="tb-page-total">
                            / {props.numPages || "—"}
                        </span>
                        <button
                            type="button"
                            class="tb-btn tb-page-btn"
                            disabled={
                                !props.numPages || props.page >= props.numPages
                            }
                            title={t.reader.nextPage}
                            aria-label={t.reader.nextPage}
                            onClick={() => stepPage(1)}
                        >
                            <Icon name="chevronRight" size={14} />
                        </button>
                    </span>

                    <span class="tb-sep tb-opt" aria-hidden="true" />
                    <ZoomSelect zoom={props.zoom} onZoom={props.onZoom} />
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
                        <span class="tb-stats-text">
                            {props.statsPill || t.reader.statsBtn}
                        </span>
                    </button>
                </Show>

                <Show when={props.mode !== "guide" || Boolean(props.onStats)}>
                    <span class="tb-sep tb-opt" aria-hidden="true" />
                </Show>

                <Show when={props.onShare}>
                    <button
                        type="button"
                        class="tb-btn tb-icon-btn tb-opt tb-share"
                        classList={{ on: !!props.shareOpen }}
                        ref={(el) => props.shareBtnRef?.(el)}
                        aria-haspopup="dialog"
                        aria-expanded={!!props.shareOpen}
                        aria-label={t.reader.share}
                        title={t.reader.shareBtnTip}
                        onClick={() => props.onShare?.()}
                    >
                        <Icon name="share" size={14} />
                    </button>
                </Show>

                <div class="tb-menu-wrap tb-opt" ref={(el) => (menuWrap = el)}>
                    <button
                        type="button"
                        class="tb-btn tb-icon-btn"
                        ref={(el) => (menuBtn = el)}
                        aria-haspopup="menu"
                        aria-expanded={menuOpen()}
                        aria-label={t.reader.download}
                        title={t.reader.download}
                        disabled={props.downloads.length === 0}
                        onPointerEnter={() => props.onOpenDownloads?.()}
                        onFocus={() => props.onOpenDownloads?.()}
                        onClick={() => {
                            props.onOpenDownloads?.();
                            setMenuOpen((v) => !v);
                        }}
                        onKeyDown={(e) =>
                            menuTriggerKey(
                                e,
                                () => setMenuOpen(true),
                                () => menuWrap,
                            )
                        }
                    >
                        <Icon name="download" size={14} />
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
                                            scheduleClose(() =>
                                                setMenuOpen(false),
                                            )
                                        }
                                    >
                                        <span>{d.label}</span>
                                    </a>
                                )}
                            </For>
                        </div>
                    </Show>
                </div>

                <Dialog
                    open={paperOpen()}
                    onClose={() => setPaperOpen(false)}
                    ariaLabel={t.reader.appearance}
                >
                    <section class="paper-dialog">
                        <header class="appearance-head">
                            <h2>{t.reader.appearance}</h2>
                            <button
                                type="button"
                                class="btn-ghost"
                                aria-label={t.pane.close}
                                onClick={() => setPaperOpen(false)}
                            >
                                <Icon name="close" size={16} />
                            </button>
                        </header>
                        <PaperPicker />
                    </section>
                </Dialog>
                {/* ⋯ 溢出菜单（桌面与窄屏共用；窄屏额外展开折叠控件） */}
                <div
                    class="tb-menu-wrap tb-more-wrap"
                    ref={(el) => (moreWrap = el)}
                >
                    <button
                        type="button"
                        class="tb-btn tb-icon-btn tb-more-btn"
                        ref={(el) => (moreBtn = el)}
                        aria-haspopup="menu"
                        aria-expanded={moreOpen()}
                        aria-label={t.reader.more}
                        title={t.reader.more}
                        onClick={() => {
                            props.onOpenDownloads?.();
                            setMoreOpen((v) => !v);
                        }}
                        onKeyDown={(e) =>
                            menuTriggerKey(
                                e,
                                () => setMoreOpen(true),
                                () => moreWrap,
                            )
                        }
                    >
                        <Icon name="moreHorizontal" size={14} />
                        <Show when={taskStore.activeCount() > 0}>
                            <span class="tb-dot" aria-hidden="true" />
                        </Show>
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
                                <Icon name="list" size={14} />
                                <span>{t.nav.tasks}</span>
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
                                    <Icon name="bookRefs" size={14} />
                                    <span>{t.citeTran.refs}</span>
                                    <Show when={(props.refsCount ?? 0) > 0}>
                                        <span class="nav-badge">
                                            {props.refsCount}
                                        </span>
                                    </Show>
                                </button>
                            </Show>
                            <Show when={props.arxivId}>
                                {(id) => (
                                    <a
                                        role="menuitem"
                                        tabIndex={-1}
                                        href={`https://arxiv.org/abs/${id()}`}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        onClick={() => scheduleClose(closeMore)}
                                    >
                                        <Icon name="external" size={14} />
                                        <span>arXiv</span>
                                    </a>
                                )}
                            </Show>
                            <div class="tb-menu-sep" />
                            <button
                                class="tb-menu-row"
                                type="button"
                                role="menuitem"
                                tabIndex={-1}
                                aria-haspopup="dialog"
                                onClick={() => {
                                    closeMore();
                                    moreBtn?.focus();
                                    setPaperOpen(true);
                                }}
                            >
                                <span class="tb-menu-label">
                                    {t.reader.appearance}
                                </span>
                                <span
                                    class="paper-current"
                                    style={
                                        readerPalette(currentPdfTheme()).style
                                    }
                                >
                                    {paperName(paperTheme.get())}
                                </span>
                                <Icon name="chevronRight" size={13} />
                            </button>
                            <button
                                type="button"
                                role="menuitem"
                                tabIndex={-1}
                                onClick={() => {
                                    props.onHelp?.();
                                    closeMore();
                                }}
                            >
                                <Icon name="help" size={14} />
                                <span>{t.reader.helpTitle}</span>
                            </button>

                            <div class="tb-menu-narrow">
                                <Show
                                    when={
                                        hasNarrowControls() ||
                                        props.downloads.length > 0
                                    }
                                >
                                    <div class="tb-menu-sep" />
                                </Show>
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
                                                <Icon name={c.icon} size={14} />
                                                <span>{c.title}</span>
                                            </button>
                                        )}
                                    </For>
                                </Show>
                                <Show when={props.mode !== "guide"}>
                                    <label class="tb-menu-row">
                                        <span class="tb-menu-label">
                                            {t.reader.zoom}
                                        </span>
                                        <ZoomSelect
                                            zoom={props.zoom}
                                            inMenu
                                            onZoom={props.onZoom}
                                        />
                                    </label>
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
                                        <Icon name="info" size={14} />
                                        <span>{t.reader.statsBtn}</span>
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
                                        <Icon name="share" size={14} />
                                        <span>{t.reader.share}</span>
                                    </button>
                                </Show>
                                <Show when={props.downloads.length > 0}>
                                    <Show when={hasNarrowControls()}>
                                        <div class="tb-menu-sep" />
                                    </Show>
                                    <For each={props.downloads}>
                                        {(d) => (
                                            <a
                                                href={d.url}
                                                download=""
                                                role="menuitem"
                                                tabIndex={-1}
                                                onClick={() =>
                                                    scheduleClose(closeMore)
                                                }
                                            >
                                                <Icon
                                                    name="download"
                                                    size={14}
                                                />
                                                <span>{d.label}</span>
                                            </a>
                                        )}
                                    </For>
                                </Show>
                            </div>
                        </div>
                    </Show>
                </div>
            </div>
        </header>
    );
}
