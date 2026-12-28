/**
 * PDF 侧边辅助控件：包含按需懒渲染的缩略图/大纲/附件侧栏（PdfSidebar）、
 * 页内查找栏（FindBar）与文档元信息弹层（DocInfo）。
 */

import {
    createEffect,
    createSignal,
    For,
    onCleanup,
    onMount,
    Show,
    untrack,
    type JSX,
} from "solid-js";
import { AnnotationEditorType } from "pdfjs-dist";
import type { PdfDocMeta, PdfOutlineNode, PdfSession } from "../pdf/pdfSession";
import { parenText, t } from "../../i18n";
import Icon from "../../components/Icon";
import { fmtBytes } from "../../taskFiles";
import { interfaceScheme } from "../../theme/preferences";
import {
    FIND_STATE,
    findCountText,
    fmtDate,
    outlineColor,
    pageSizeText,
    type FindCount,
} from "../logic/paneUtils";

export type SideTab = "thumbs" | "outline" | "attach";

const THUMB_W = 136;
const TOP_OVERLAY_SEL =
    "dialog[open], .paper-dialog, .cite-card, .usage-card, .latex-card, .kbd-help-card, .help-ov, .kbd-help, .findbar, .docinfo, .ctx-menu, .floatbar, .share-pop, .stats-pop, .refs-panel, .tb-menu";
const MODAL_OVERLAY_SEL =
    "dialog[open], .paper-dialog, .cite-card, .usage-card, .latex-card, .kbd-help-card, .help-ov, .kbd-help, .findbar, .docinfo, .ctx-menu, .share-pop, .stats-pop, .refs-panel, .tb-menu";

// ================================================================ 懒渲染缩略图条

function ThumbTile(props: {
    pageNum: number;
    selected: boolean;
    session: PdfSession;
    onPick(): void;
}) {
    let canvasEl!: HTMLCanvasElement;
    let hostEl!: HTMLDivElement;
    const [visible, setVisible] = createSignal(false);
    let renderedKey = "";

    onCleanup(() => {
        if (canvasEl) {
            canvasEl.width = 0;
            canvasEl.height = 0;
        }
    });

    onMount(() => {
        if (typeof IntersectionObserver !== "function") {
            setVisible(true);
            return;
        }
        const io = new IntersectionObserver(
            (entries) => {
                if (entries.some((e) => e.isIntersecting)) {
                    setVisible(true);
                    io.disconnect();
                }
            },
            { rootMargin: "200px 0px" },
        );
        io.observe(hostEl);
        onCleanup(() => io.disconnect());
    });

    createEffect(() => {
        if (!visible()) return;
        const doc = props.session.document();
        const epoch = props.session.themeEpoch();
        if (!doc) return;
        const key = `${props.pageNum}|${epoch}`;
        if (renderedKey === key) return;

        let cancelled = false;
        let renderTask: { cancel(): void; promise: Promise<void> } | null =
            null;
        void doc
            .getPage(props.pageNum)
            .then((page) => {
                if (cancelled) return;
                const vp1 = page.getViewport({ scale: 1 });
                const scale = vp1.width > 0 ? THUMB_W / vp1.width : 0.2;
                const dpr = Math.min(window.devicePixelRatio || 1, 2);
                const vp = page.getViewport({ scale: scale * dpr });
                canvasEl.width = Math.max(1, Math.floor(vp.width));
                canvasEl.height = Math.max(1, Math.floor(vp.height));
                canvasEl.style.width = `${THUMB_W}px`;
                canvasEl.style.height = `${Math.round(vp.height / dpr)}px`;
                const ctx = canvasEl.getContext("2d");
                if (!ctx) return;
                renderTask = page.render({
                    canvasContext: ctx,
                    canvas: canvasEl,
                    viewport: vp,
                });
                return renderTask.promise.then(() => {
                    if (!cancelled) renderedKey = key;
                });
            })
            .catch(() => {
                /* 取消渲染或卸载 */
            });

        onCleanup(() => {
            cancelled = true;
            try {
                renderTask?.cancel();
            } catch {
                /* 取消渲染异常可忽略 */
            }
        });
    });

    return (
        <div
            ref={(el) => (hostEl = el)}
            class="thumb-item"
            classList={{ selected: props.selected }}
        >
            <button
                type="button"
                class="thumb-btn"
                page-number={props.pageNum}
                onClick={() => props.onPick()}
            >
                <canvas
                    ref={(el) => (canvasEl = el)}
                    width={THUMB_W}
                    height={Math.round(THUMB_W * 1.35)}
                />
                <span class="thumb-num">{props.pageNum}</span>
            </button>
        </div>
    );
}

// ================================================================ 递归大纲节点

function OutlineItem(props: {
    item: PdfOutlineNode;
    session: PdfSession;
    onJumpDest?(dest: unknown): void;
}) {
    const item = untrack(() => props.item);
    const [open, setOpen] = createSignal(true);
    const kids = () => item.items ?? [];
    const clickable = () => !!(item.dest || item.url);

    const go = () => {
        if (item.url) {
            window.open(item.url, "_blank", "noopener,noreferrer");
            return;
        }
        if (item.dest) {
            if (props.onJumpDest) {
                props.onJumpDest(item.dest);
            } else {
                void props.session.linkService
                    .goToDestination(item.dest as string | unknown[])
                    .catch(() => undefined);
            }
        }
    };

    return (
        <li>
            <div class="ol-row">
                <button
                    type="button"
                    class="ol-caret"
                    classList={{ off: !kids().length }}
                    aria-label={open() ? t.pane.collapse : t.pane.expand}
                    aria-expanded={kids().length ? open() : undefined}
                    disabled={!kids().length}
                    onClick={() => setOpen((v) => !v)}
                >
                    {kids().length ? (open() ? "▾" : "▸") : ""}
                </button>
                <button
                    type="button"
                    class="ol-item"
                    disabled={!clickable()}
                    style={{
                        "font-weight": item.bold ? "700" : undefined,
                        "font-style": item.italic ? "italic" : undefined,
                        color: outlineColor(item.color, {
                            dark: interfaceScheme() === "dark",
                        }),
                    }}
                    onClick={go}
                >
                    {item.title || "—"}
                </button>
            </div>
            <Show when={kids().length && open()}>
                <ul class="ol-list">
                    <For each={kids()}>
                        {(child) => (
                            <OutlineItem
                                item={child}
                                session={props.session}
                                onJumpDest={props.onJumpDest}
                            />
                        )}
                    </For>
                </ul>
            </Show>
        </li>
    );
}

// ================================================================ 侧栏 Rail + Drawer

export function PdfSidebar(props: {
    session(): PdfSession | null;
    onOpenFind(): void;
    findBtnRef?(el: HTMLButtonElement): void;
    onToggleInfo(): void;
    onOutlineJump?(dest: unknown): void;
    annotName?: string;
}) {
    const [tab, setTab] = createSignal<SideTab | null>(null);
    const [saving, setSaving] = createSignal(false);
    const toggle = (k: SideTab) => setTab((cur) => (cur === k ? null : k));
    let railEl: HTMLElement | undefined;
    let sideEl: HTMLElement | undefined;
    const railBtnRefs = new Map<SideTab, HTMLButtonElement>();
    const narrowQuery =
        typeof window !== "undefined"
            ? window.matchMedia?.("(max-width: 960px)")
            : undefined;
    const [narrowDrawer, setNarrowDrawer] = createSignal(
        !!narrowQuery?.matches,
    );
    onMount(() => {
        if (!narrowQuery) return;
        const onChange = () => setNarrowDrawer(narrowQuery.matches);
        narrowQuery.addEventListener?.("change", onChange);
        onCleanup(() => narrowQuery.removeEventListener?.("change", onChange));
    });
    // 窄屏下侧栏为浮动抽屉：挂冒泡监听让全局 EscStack（editor > cite > find > menu > info > help > sel）
    // 优先消费 Escape；外部点击亦跳过已打开的顶层浮层，避免误关抽屉背后的弹层。
    createEffect(() => {
        if (!tab() || !narrowDrawer()) return;
        const onDown = (e: PointerEvent) => {
            const target = e.target;
            if (!(target instanceof Node)) return;
            if (railEl?.contains(target) || sideEl?.contains(target)) return;
            if (target instanceof Element && target.closest(TOP_OVERLAY_SEL))
                return;
            setTab(null);
        };
        const onKey = (e: KeyboardEvent) => {
            if (e.key !== "Escape" || e.defaultPrevented) return;
            if (
                e.target instanceof Element &&
                (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) ||
                    (e.target as HTMLElement).isContentEditable)
            )
                return;
            if (document.querySelector(MODAL_OVERLAY_SEL)) return;
            const prev = untrack(tab);
            setTab(null);
            if (prev) railBtnRefs.get(prev)?.focus();
        };
        document.addEventListener("pointerdown", onDown);
        document.addEventListener("keydown", onKey);
        onCleanup(() => {
            document.removeEventListener("pointerdown", onDown);
            document.removeEventListener("keydown", onKey);
        });
    });

    const outline = () => props.session()?.outline() ?? null;
    const attachments = () => props.session()?.attachments() ?? [];
    const pageList = () => {
        const n = props.session()?.numPages() ?? 0;
        return Array.from({ length: n }, (_, i) => i + 1);
    };
    const curPage = () => props.session()?.pageNumber() ?? 1;

    const annotOn = () =>
        props.session()?.annotationEditorMode() ===
        AnnotationEditorType.HIGHLIGHT;
    const toggleAnnot = () =>
        props
            .session()
            ?.setAnnotationEditorMode(
                annotOn()
                    ? AnnotationEditorType.NONE
                    : AnnotationEditorType.HIGHLIGHT,
            );
    const hasAnnot = () => props.session()?.hasAnnot() ?? false;

    // 存在未下载的高亮批注时拦截离开页面，避免会话内批注意外丢失
    createEffect(() => {
        if (!hasAnnot()) return;
        const onBeforeUnload = (e: BeforeUnloadEvent) => {
            e.preventDefault();
            e.returnValue = t.pane.annotLeaveConfirm;
            return e.returnValue;
        };
        window.addEventListener("beforeunload", onBeforeUnload);
        onCleanup(() =>
            window.removeEventListener("beforeunload", onBeforeUnload),
        );
    });

    const annotFile = () => {
        if (props.annotName) return props.annotName;
        const base = (props.session()?.meta().filename ?? "document").replace(
            /\.pdf$/i,
            "",
        );
        return `${base}-annotated.pdf`;
    };

    const saveAnnot = async () => {
        const s = props.session();
        if (!s || !hasAnnot() || saving()) return;
        setSaving(true);
        try {
            await s.saveAnnotated(annotFile());
        } finally {
            setSaving(false);
        }
    };

    const TABS: { key: SideTab; icon: JSX.Element; label: string }[] = [
        {
            key: "thumbs",
            icon: <Icon name="grid" size={15} />,
            label: t.pane.thumbs,
        },
        {
            key: "outline",
            icon: <Icon name="list" size={15} />,
            label: t.pane.outline,
        },
        {
            key: "attach",
            icon: <Icon name="paperclip" size={15} />,
            label: t.pane.attach,
        },
    ];

    const tabLabel = () =>
        TABS.find((b) => b.key === tab())?.label ?? t.pane.rail;

    return (
        <>
            <nav
                ref={(el) => (railEl = el)}
                class="pane-rail"
                aria-label={t.pane.rail}
            >
                <For each={TABS}>
                    {(b) => (
                        <button
                            ref={(el) => railBtnRefs.set(b.key, el)}
                            type="button"
                            class="rail-btn"
                            classList={{ on: tab() === b.key }}
                            title={b.label}
                            aria-label={b.label}
                            aria-pressed={tab() === b.key}
                            onClick={() => toggle(b.key)}
                        >
                            {b.icon}
                        </button>
                    )}
                </For>
                <span class="rail-sep" aria-hidden="true" />
                <button
                    type="button"
                    class="rail-btn"
                    ref={(el) => props.findBtnRef?.(el)}
                    title={parenText(t.pane.find, "Ctrl+F")}
                    aria-label={t.pane.find}
                    onClick={() => props.onOpenFind()}
                >
                    <Icon name="search" size={15} />
                </button>
                <button
                    type="button"
                    class="rail-btn"
                    title={t.pane.info}
                    aria-label={t.pane.info}
                    onClick={() => props.onToggleInfo()}
                >
                    <Icon name="info" size={15} />
                </button>
                <button
                    type="button"
                    class="rail-btn"
                    classList={{ on: annotOn() }}
                    title={annotOn() ? t.pane.annotOffTip : t.pane.annotTip}
                    aria-label={t.pane.annot}
                    aria-pressed={annotOn()}
                    onClick={toggleAnnot}
                >
                    <Icon name="edit" size={15} />
                </button>
                <button
                    type="button"
                    class="rail-btn"
                    classList={{ "has-annot": hasAnnot() }}
                    disabled={!hasAnnot() || saving()}
                    title={
                        hasAnnot() ? t.pane.annotUnsaved : t.pane.annotSaveEmpty
                    }
                    aria-label={t.pane.annotSave}
                    onClick={() => void saveAnnot()}
                >
                    <Icon name="download" size={15} />
                    <Show when={hasAnnot()}>
                        <span class="rail-dot" aria-hidden="true" />
                    </Show>
                </button>
            </nav>
            <Show when={tab()}>
                <aside
                    ref={(el) => (sideEl = el)}
                    class="pane-side"
                    aria-label={tabLabel()}
                >
                    <Show when={tab() === "thumbs" && props.session()}>
                        {(s) => (
                            <div class="side-fill side-thumbs">
                                <For each={pageList()}>
                                    {(n) => (
                                        <ThumbTile
                                            pageNum={n}
                                            selected={curPage() === n}
                                            session={s()}
                                            onPick={() => s().gotoPage(n)}
                                        />
                                    )}
                                </For>
                            </div>
                        )}
                    </Show>
                    <Show when={tab() === "outline" && props.session()}>
                        {(s) => (
                            <div class="side-fill side-body">
                                <Show
                                    when={outline()?.length ? outline() : null}
                                    keyed
                                    fallback={
                                        <p class="side-empty muted">
                                            {t.pane.noOutline}
                                        </p>
                                    }
                                >
                                    {(items) => (
                                        <ul class="ol-list ol-root">
                                            <For each={items}>
                                                {(item) => (
                                                    <OutlineItem
                                                        item={item}
                                                        session={s()}
                                                        onJumpDest={
                                                            props.onOutlineJump
                                                        }
                                                    />
                                                )}
                                            </For>
                                        </ul>
                                    )}
                                </Show>
                            </div>
                        )}
                    </Show>
                    <Show when={tab() === "attach"}>
                        <div class="side-fill side-body">
                            <Show
                                when={
                                    attachments().length ? attachments() : null
                                }
                                keyed
                                fallback={
                                    <p class="side-empty muted">
                                        {t.pane.noAttach}
                                    </p>
                                }
                            >
                                {(list) => (
                                    <ul class="att-list">
                                        <For each={list}>
                                            {(a) => (
                                                <li>
                                                    <button
                                                        type="button"
                                                        class="att-item"
                                                        title={a.filename}
                                                        onClick={() =>
                                                            props
                                                                .session()
                                                                ?.openOrDownloadData(
                                                                    a.content,
                                                                    a.filename,
                                                                )
                                                        }
                                                    >
                                                        <span class="att-name">
                                                            {a.filename}
                                                        </span>
                                                        <span class="att-size muted">
                                                            {fmtBytes(
                                                                a.content
                                                                    .length,
                                                            )}
                                                        </span>
                                                    </button>
                                                </li>
                                            )}
                                        </For>
                                    </ul>
                                )}
                            </Show>
                        </div>
                    </Show>
                </aside>
            </Show>
        </>
    );
}

// ================================================================ FindBar

export interface EventBusLike {
    on(ev: string, fn: (e: object) => void): void;
    off(ev: string, fn: (e: object) => void): void;
    dispatch(ev: string, data: object): void;
}

export function FindBar(props: {
    eventBus(): EventBusLike | null | undefined;
    open: boolean;
    inputRef?(el: HTMLInputElement): void;
    onClose(): void;
}) {
    const [query, setQuery] = createSignal("");
    const [count, setCount] = createSignal<FindCount | null>(null);
    const [state, setState] = createSignal<number | null>(null);
    const [hlAll, setHlAll] = createSignal(true);
    const [matchCase, setMatchCase] = createSignal(false);
    const [entireWord, setEntireWord] = createSignal(false);
    const [matchDiac, setMatchDiac] = createSignal(false);

    let debTimer = 0;
    const DEBOUNCE_MS = 250;
    onCleanup(() => window.clearTimeout(debTimer));

    const emit = (type?: string, findPrevious = false) => {
        window.clearTimeout(debTimer);
        debTimer = 0;
        const bus = props.eventBus();
        if (!bus || !props.open) return;
        bus.dispatch("find", {
            type,
            query: query(),
            phraseSearch: true,
            caseSensitive: matchCase(),
            entireWord: entireWord(),
            highlightAll: hlAll(),
            matchDiacritics: matchDiac(),
            findPrevious,
        });
    };

    const emitDebounced = () => {
        window.clearTimeout(debTimer);
        debTimer = window.setTimeout(() => emit(), DEBOUNCE_MS);
    };

    createEffect(() => {
        const bus = props.eventBus();
        if (!bus) return;
        const onCount = (e: object) =>
            setCount((e as { matchesCount: FindCount }).matchesCount);
        const onState = (e: object) => {
            const d = e as { state: number; matchesCount?: FindCount };
            setState(d.state);
            if (d.matchesCount) setCount(d.matchesCount);
        };
        bus.on("updatefindmatchescount", onCount);
        bus.on("updatefindcontrolstate", onState);
        onCleanup(() => {
            bus.off("updatefindmatchescount", onCount);
            bus.off("updatefindcontrolstate", onState);
        });
    });

    const close = () => {
        window.clearTimeout(debTimer);
        debTimer = 0;
        props.eventBus()?.dispatch("findbarclose", {});
        setCount(null);
        setState(null);
        props.onClose();
    };

    let wasOpen = false;
    createEffect(() => {
        const now = props.open;
        untrack(() => {
            if (now && !wasOpen && query()) emit();
            else if (!now && wasOpen) {
                setCount(null);
                setState(null);
            }
            wasOpen = now;
        });
    });

    const onKeyDown = (e: KeyboardEvent) => {
        if (e.key === "Enter") {
            e.preventDefault();
            emit("again", e.shiftKey);
        }
    };

    const notFound = () => state() === FIND_STATE.notFound && query() !== "";

    return (
        <Show when={props.open}>
            <div class="findbar" role="search">
                <div class="fb-row">
                    <input
                        ref={(el) => props.inputRef?.(el)}
                        type="text"
                        class="fb-input"
                        classList={{ notfound: notFound() }}
                        placeholder={t.pane.findPlaceholder}
                        aria-label={t.pane.find}
                        value={query()}
                        onInput={(e) => {
                            setQuery(e.currentTarget.value);
                            emitDebounced();
                        }}
                        onKeyDown={onKeyDown}
                    />
                    <button
                        type="button"
                        class="fb-btn"
                        title={t.pane.findPrev}
                        aria-label={t.pane.findPrev}
                        disabled={!query()}
                        onClick={() => emit("again", true)}
                    >
                        <Icon name="arrowUp" size={14} />
                    </button>
                    <button
                        type="button"
                        class="fb-btn"
                        title={t.pane.findNext}
                        aria-label={t.pane.findNext}
                        disabled={!query()}
                        onClick={() => emit("again")}
                    >
                        <Icon name="arrowDown" size={14} />
                    </button>
                    <span class="fb-count" aria-live="polite">
                        {findCountText(
                            state(),
                            count(),
                            query() ? t.pane.findNone : "",
                        )}
                    </span>
                    <button
                        type="button"
                        class="fb-btn"
                        title={t.pane.findClose}
                        aria-label={t.pane.findClose}
                        onClick={close}
                    >
                        <Icon name="close" size={14} />
                    </button>
                </div>
                <div class="fb-opts">
                    <label>
                        <input
                            type="checkbox"
                            checked={hlAll()}
                            onChange={(e) => {
                                setHlAll(e.currentTarget.checked);
                                emit("highlightallchange");
                            }}
                        />
                        {t.pane.highlightAll}
                    </label>
                    <label>
                        <input
                            type="checkbox"
                            checked={matchCase()}
                            onChange={(e) => {
                                setMatchCase(e.currentTarget.checked);
                                emit();
                            }}
                        />
                        {t.pane.matchCase}
                    </label>
                    <label>
                        <input
                            type="checkbox"
                            checked={entireWord()}
                            onChange={(e) => {
                                setEntireWord(e.currentTarget.checked);
                                emit();
                            }}
                        />
                        {t.pane.entireWord}
                    </label>
                    <label>
                        <input
                            type="checkbox"
                            checked={matchDiac()}
                            onChange={(e) => {
                                setMatchDiac(e.currentTarget.checked);
                                emit();
                            }}
                        />
                        {t.pane.matchDiacritics}
                    </label>
                </div>
            </div>
        </Show>
    );
}

// ================================================================ DocInfo

export function DocInfo(props: {
    meta: PdfDocMeta;
    numPages: number;
    onClose(): void;
}) {
    const rows = (): [string, string][] => {
        const s = props.meta;
        return (
            [
                [t.pane.fFilename, s.filename],
                [t.pane.fTitle, s.title],
                [t.pane.fAuthor, s.author],
                [t.pane.fSubject, s.subject],
                [t.pane.fKeywords, s.keywords],
                [t.pane.fCreator, s.creator],
                [t.pane.fProducer, s.producer],
                [t.pane.fVersion, s.version],
                [
                    t.pane.fPages,
                    props.numPages ? String(props.numPages) : undefined,
                ],
                [
                    t.pane.fPageSize,
                    s.pageSize
                        ? pageSizeText(s.pageSize, {
                              portrait: t.pane.portrait,
                              landscape: t.pane.landscape,
                          })
                        : undefined,
                ],
                [
                    t.pane.fSize,
                    s.filesize != null ? fmtBytes(s.filesize) : undefined,
                ],
                [
                    t.pane.fLinearized,
                    s.isLinearized == null
                        ? undefined
                        : s.isLinearized
                          ? t.pane.yes
                          : t.pane.no,
                ],
                [
                    t.pane.fCreated,
                    s.creationDate ? fmtDate(s.creationDate) : undefined,
                ],
                [
                    t.pane.fModified,
                    s.modificationDate
                        ? fmtDate(s.modificationDate)
                        : undefined,
                ],
            ] as [string, string | undefined][]
        ).filter(([, v]) => !!v) as [string, string][];
    };

    return (
        <div class="docinfo" role="dialog" aria-label={t.pane.info}>
            <div class="docinfo-head">
                <h3>{t.pane.info}</h3>
                <button
                    type="button"
                    class="fb-btn"
                    title={t.pane.close}
                    aria-label={t.pane.close}
                    onClick={() => props.onClose()}
                >
                    <Icon name="close" size={14} />
                </button>
            </div>
            <dl class="docinfo-grid">
                <For each={rows()}>
                    {([k, v]) => (
                        <>
                            <dt>{k}</dt>
                            <dd>{v}</dd>
                        </>
                    )}
                </For>
            </dl>
        </div>
    );
}
