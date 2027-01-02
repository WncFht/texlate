// 发现页保留榜单、检索和滚动位置，返回时复用当前会话。
import {
    createMemo,
    createSignal,
    For,
    onCleanup,
    onMount,
    Show,
    untrack,
} from "solid-js";
import { api, type DiscoverHit, type DiscoverPaper } from "../api/client";
import { createDebouncedAxSearch } from "../arxivSearch";
import { taskStore } from "../stores/tasks";
import { canRead, matchesPaper, paperLabel, searchWords } from "../library";
import Link from "../components/Link";
import { hrefOf, navigate } from "../router";
import {
    arxivCardId,
    dedup,
    FEED_TTL_MS,
    readFeedCache,
    writeFeedCache,
} from "../discover/feed";
import { parseArxivId } from "../arxivId";
import { RefTaskChip } from "../components/RefTaskChip";
import { fmt, t } from "../i18n";
import "../styles/discover.css";

const PAGE_SIZE = 24;

const SORTS = [
    { value: "Hot", key: "hot" },
    { value: "Views", key: "views" },
    { value: "Likes", key: "likes" },
    { value: "GitHub", key: "github" },
    { value: "Comments", key: "comments" },
    { value: "Recent", key: "recent" },
] as const;

const INTERVALS = [
    { value: "3 Days", key: "d3" },
    { value: "7 Days", key: "d7" },
    { value: "30 Days", key: "d30" },
    { value: "90 Days", key: "d90" },
    { value: "All time", key: "all" },
] as const;

// ---- 会话级模块态：路由往返保留选择与已加载页（TTL 内不回流重拉） ----
const [sort, setSort] = createSignal<string>("Hot");
const [period, setPeriod] = createSignal<string>("7 Days");
const [papers, setPapers] = createSignal<DiscoverPaper[]>([]);
const [page, setPage] = createSignal(0);
const [endFeed, setEndFeed] = createSignal(false);
const [loading, setLoading] = createSignal(false);
const [failed, setFailed] = createSignal(false);
// 快搜关键词与结果同挂模块态：切往首页预填后再返回 Discover 可保留当前检索现场
const [query, setQuery] = createSignal("");
// hits=null=未发起/已清空；[]=搜过无匹配——两态驱动结果区显隐
const [hits, setHits] = createSignal<DiscoverHit[] | null>(null);
let lastFeedAt = 0;
let scrollY = 0;
const [searchError, setSearchError] = createSignal(false);
/** feed 请求代次——每次 fetchPage 自增，落地时 seq 不一致即丢弃（切榜/翻页顶替） */
let feedSeq = 0;

// ---- 第一页 sessionStorage SWR：reload/超 TTL 先即渲缓存再后台纠偏 ----
// 缓存读写/去重纯函数在 discover/feed.ts（TTL/容量常量同出一处，vitest 直测）

const feedCacheKey = () => `${sort()}|${period()}`;

const cardDesc = (p: DiscoverPaper): string => p.feed_description || "";

/** meta 行：浏览数 · 发表日期 · GitHub stars（按时间窗口选择浏览口径） */
const cardMeta = (p: DiscoverPaper): string => {
    const parts: string[] = [];
    const v = p.metrics?.visits_count as
        { last_7_days?: number; all?: number } | undefined;
    const visits =
        period() === "3 Days" || period() === "7 Days"
            ? (v?.last_7_days ?? v?.all)
            : (v?.all ?? v?.last_7_days);
    if (visits != null) {
        parts.push(fmt(t.discover.views, { n: visits }));
    }
    const date = p.publication_date?.slice(0, 10);
    if (date) parts.push(date);
    if (p.github_stars) parts.push(`★ ${p.github_stars}`); // 0 star 不出徽
    return parts.join(" · ");
};

// ---- 密度控制：每行 2..6 张卡（默认 3——预览可读），sessionStorage 持久 ----
const DENSITY_KEY = "texlate.discover.cols";

const readDensity = () => {
    try {
        const n = Number(sessionStorage.getItem(DENSITY_KEY));
        return Number.isInteger(n) && n >= 2 && n <= 6 ? n : 3;
    } catch {
        return 3;
    }
};

const [density, setDensity] = createSignal(readDensity());

/** 密度持久化——+/- 两钮共用（sessionStorage 失败仅丢持久，不挡交互） */
const persistDensity = () => {
    try {
        sessionStorage.setItem(DENSITY_KEY, String(density()));
    } catch {
        /* 忽略 */
    }
};

/** 搜索命中外链：合法 arXiv id 跳 arXiv；否则回退至 http(s) 原链接或 alphaXiv */
const hitHref = (
    h: DiscoverHit,
    arxivId: string | null,
): string | undefined => {
    if (arxivId) return `https://arxiv.org/abs/${arxivId}`;
    if (h.link && /^https?:\/\//i.test(h.link)) return h.link;
    if (typeof h.paperId === "string" && h.paperId)
        return `https://www.alphaxiv.org/abs/${encodeURIComponent(h.paperId)}`;
    return undefined;
};

/** 骨架卡：与 .ax-card 解剖一致（16:9 图区 + 两行文本）防跳动 */
const SkelCards = (props: { n: number }) => (
    <For each={Array.from({ length: props.n })}>
        {() => (
            <article class="ax-card ax-skel" aria-hidden="true">
                <i class="sk-img" />
                <i class="sk-line" />
                <i class="sk-line short" />
            </article>
        )}
    </For>
);

export default function Discover() {
    let scroller: HTMLElement | undefined;
    // 浏览器默认 lazy 在长列表上仍会一次请求数屏大图，仅对非首行卡按滚动容器预取
    let thumbs: IntersectionObserver | null = null;
    const ensureThumbs = () => {
        if (thumbs || typeof IntersectionObserver === "undefined")
            return thumbs;
        thumbs = new IntersectionObserver(
            (entries, observer) => {
                for (const { target, isIntersecting } of entries) {
                    if (
                        !isIntersecting ||
                        !(target instanceof HTMLImageElement)
                    )
                        continue;
                    observer.unobserve(target);
                    if (target.dataset.src) target.src = target.dataset.src;
                }
            },
            { root: scroller ?? null, rootMargin: "180px 0px" },
        );
        return thumbs;
    };
    onCleanup(() => thumbs?.disconnect());
    const axSearch = createDebouncedAxSearch({
        onClear: () => setHits(null),
        onResult: setHits,
        onError: () => {
            setSearchError(true);
            setHits([]);
        },
    });
    onCleanup(axSearch.cancel);
    const localPapers = createMemo(() => {
        const words = searchWords(query());
        if (!words.length) return [];
        return taskStore
            .tasks()
            .filter((row) => canRead(row) && matchesPaper(row, words))
            .slice(0, 4);
    });

    const fetchPage = async (p: number) => {
        // 翻页防并发重复提交；首屏 p === 1 走 feedSeq 代次顶替旧请求
        if (p > 1 && loading()) return;
        const seq = ++feedSeq;
        setLoading(true);
        try {
            const res = await api.discoverFeed({
                sort: sort(),
                interval: period(),
                page: p,
                pageSize: PAGE_SIZE,
            });
            // 被顶替的响应整包丢弃——数据/状态/lastFeedAt 都不落
            if (seq !== feedSeq) return;
            const rows = res.papers ?? [];
            let addedCount = 0;
            if (p === 1) {
                // 整页替换：缓存命中残留/旧榜单不混入；缓存写展示口径
                const seen = new Set<string>();
                const fresh = dedup(rows, seen);
                addedCount = fresh.length;
                setPapers(fresh);
                writeFeedCache(feedCacheKey(), fresh);
            } else {
                // 跨页去重（榜单流动可能把同篇推回后页）——按卡 id 稳定键
                const prev = papers();
                const fresh = dedup(
                    rows,
                    new Set(
                        prev.map(arxivCardId).filter((k): k is string => !!k),
                    ),
                );
                addedCount = fresh.length;
                if (addedCount > 0) setPapers([...prev, ...fresh]);
            }
            setPage(p);
            // 返回不足一页或去重/过滤后零新增时终止翻页，避免无限点击「加载更多」空转；
            // 按原始 rows.length 判定，避免混入非 arXiv 条目被过滤后误判尾页
            if (rows.length < PAGE_SIZE || addedCount === 0) setEndFeed(true);
            setFailed(false);
            lastFeedAt = Date.now();
        } catch {
            if (seq === feedSeq) setFailed(true);
        } finally {
            if (seq === feedSeq) setLoading(false);
        }
    };

    /** 切榜/切窗口/失败重试同一出口：缓存命中即渲（后台纠偏），否则骨架 */
    const resetFeed = () => {
        lastFeedAt = 0;
        scrollY = 0;
        if (scroller) scroller.scrollTop = 0;
        setPage(0);
        setEndFeed(false);
        setFailed(false);
        setPapers(readFeedCache(feedCacheKey()) ?? []);
        void fetchPage(1);
    };

    // chips 不设 loading 闸——切换即时生效，被顶替的请求靠 feedSeq 丢
    const pickSort = (v: string) => {
        if (v === sort()) return;
        setSort(v);
        resetFeed();
    };
    const pickInterval = (v: string) => {
        if (v === period()) return;
        setPeriod(v);
        resetFeed();
    };

    onMount(() => {
        if (scroller) {
            scroller.scrollTop = scrollY;
            const remember = () => {
                if (scroller) scrollY = scroller.scrollTop;
            };
            scroller.addEventListener("scroll", remember, { passive: true });
            onCleanup(() => scroller?.removeEventListener("scroll", remember));
        }
        // 卸载前检索在途无结果或上次快搜失败，返回时清错重拉
        if (query().trim() && (hits() === null || searchError())) {
            setSearchError(false);
            setHits(null);
            axSearch.feed(query());
        }
        // 会话态残留：TTL 内原样呈现（含滚动深度）且不打断在途首屏请求；超时回第一页
        if (
            !loading() &&
            (!papers().length || Date.now() - lastFeedAt > FEED_TTL_MS)
        ) {
            resetFeed();
        }
    });

    /** 300ms 防抖快搜；清空查询即回榜单（seq 防慢响应盖新查询） */
    const onSearchInput = (v: string) => {
        setSearchError(false);
        setHits(null);
        setQuery(v);
        if (scroller) scroller.scrollTop = 0;
        axSearch.feed(v);
    };

    const searching = () => query().trim().length > 0;

    return (
        <main class="page discover" ref={(el) => (scroller = el)}>
            <h1 class="page-title">
                {t.discover.title}
                <span class="ax-via">{t.discover.via}</span>
            </h1>
            <div class="disc-controls">
                <div
                    class="task-chips"
                    role="group"
                    aria-label={t.discover.sort}
                >
                    <For each={SORTS}>
                        {(s) => (
                            <button
                                type="button"
                                class="task-chip"
                                classList={{ on: sort() === s.value }}
                                aria-pressed={sort() === s.value}
                                onClick={() => pickSort(s.value)}
                            >
                                {t.discover.sorts[s.key]}
                            </button>
                        )}
                    </For>
                </div>
                <div
                    class="task-chips"
                    role="group"
                    aria-label={t.discover.interval}
                >
                    <For each={INTERVALS}>
                        {(i) => (
                            <button
                                type="button"
                                class="task-chip"
                                classList={{ on: period() === i.value }}
                                aria-pressed={period() === i.value}
                                onClick={() => pickInterval(i.value)}
                            >
                                {t.discover.intervals[i.key]}
                            </button>
                        )}
                    </For>
                </div>
                {/* 密度步进：每行 2..6 张——调大读字、调小扫榜；窄屏由 CSS 断点逐级封顶 */}
                <div
                    class="ax-density"
                    role="group"
                    aria-label={t.discover.density}
                    title={t.discover.density}
                >
                    <button
                        type="button"
                        class="ax-den-btn"
                        disabled={density() <= 2}
                        aria-label={`${t.discover.density} −`}
                        onClick={() => {
                            setDensity((d) => Math.max(2, d - 1));
                            persistDensity();
                        }}
                    >
                        −
                    </button>
                    <span class="ax-den-n">{density()}</span>
                    <button
                        type="button"
                        class="ax-den-btn"
                        disabled={density() >= 6}
                        aria-label={`${t.discover.density} +`}
                        onClick={() => {
                            setDensity((d) => Math.min(6, d + 1));
                            persistDensity();
                        }}
                    >
                        +
                    </button>
                </div>
                <input
                    class="disc-search"
                    type="search"
                    placeholder={t.discover.searchPlaceholder}
                    aria-label={t.discover.searchLabel}
                    value={query()}
                    onInput={(e) => onSearchInput(e.currentTarget.value)}
                />
            </div>

            <Show
                when={!searching()}
                fallback={
                    <div class="disc-hits">
                        <Show when={localPapers().length}>
                            <strong class="disc-local-label">
                                {t.home.tasks}
                            </strong>
                            <For each={localPapers()}>
                                {(row) => (
                                    <Link
                                        class="disc-hit disc-local"
                                        to={hrefOf({
                                            page: "reader",
                                            taskId: row.task_id,
                                        })}
                                    >
                                        <span class="disc-hit-body">
                                            {paperLabel(row)}
                                        </span>
                                        <span class="disc-local-read">
                                            {row.last_read_at
                                                ? t.home.resume
                                                : t.home.readNow}
                                        </span>
                                    </Link>
                                )}
                            </For>
                            <strong class="disc-local-label">alphaXiv</strong>
                        </Show>
                        <Show when={hits() === null}>
                            <For each={[0, 1, 2]}>
                                {() => <div class="disc-hit skel" />}
                            </For>
                        </Show>
                        <Show when={hits() !== null && !hits()!.length}>
                            <p class="disc-empty muted">
                                {searchError()
                                    ? t.discover.failed
                                    : t.discover.searchEmpty}
                            </p>
                        </Show>
                        <For each={hits() ?? []}>
                            {(h) => {
                                const arxivId =
                                    typeof h.paperId === "string"
                                        ? parseArxivId(h.paperId)
                                        : null;
                                const href = hitHref(h, arxivId);
                                return (
                                    <div class="disc-hit">
                                        <div class="disc-hit-body">
                                            <Show
                                                when={href}
                                                fallback={
                                                    <span class="disc-hit-title">
                                                        {h.title ?? h.paperId}
                                                    </span>
                                                }
                                            >
                                                {(url) => (
                                                    <a
                                                        class="disc-hit-title"
                                                        href={url()}
                                                        target="_blank"
                                                        rel="noopener"
                                                    >
                                                        {h.title ??
                                                            arxivId ??
                                                            h.paperId}
                                                    </a>
                                                )}
                                            </Show>
                                            <Show when={h.snippet}>
                                                <span class="disc-hit-snippet">
                                                    {h.snippet}
                                                </span>
                                            </Show>
                                        </div>
                                        <Show when={arxivId}>
                                            {(pid) => (
                                                <RefTaskChip
                                                    arxivId={pid()}
                                                    onTranslate={() =>
                                                        navigate(
                                                            hrefOf({
                                                                page: "home",
                                                                arxivId: pid(),
                                                            }),
                                                        )
                                                    }
                                                />
                                            )}
                                        </Show>
                                    </div>
                                );
                            }}
                        </For>
                    </div>
                }
            >
                <Show when={failed() && !papers().length && !loading()}>
                    <div class="disc-fail">
                        <p class="form-error">{t.discover.failed}</p>
                        <button
                            type="button"
                            class="btn-ghost"
                            onClick={resetFeed}
                        >
                            {t.discover.retry}
                        </button>
                    </div>
                </Show>
                <div
                    class="ax-grid"
                    classList={{ dense: density() >= 5 }}
                    data-cols={density()}
                    aria-busy={loading()}
                >
                    <For each={papers()}>
                        {(p, i) => {
                            const id = arxivCardId(p) ?? "";
                            const meta = () => cardMeta(p);
                            const [imgFailed, setImgFailed] =
                                createSignal(false);
                            const showThumb = () =>
                                Boolean(p.image_url && !imgFailed());
                            const eager = untrack(() => i() < density());
                            const obs = eager ? null : ensureThumbs();
                            return (
                                <article class="ax-card">
                                    {/* 卡体 → arXiv 摘要页（新标签看英文原文）；
                                        翻译入口在卡底 RefTaskChip 实时态按钮 */}
                                    <a
                                        class="ax-card-top"
                                        href={
                                            id
                                                ? `https://arxiv.org/abs/${id}`
                                                : undefined
                                        }
                                        target="_blank"
                                        rel="noopener"
                                    >
                                        <Show
                                            when={showThumb()}
                                            fallback={
                                                <div
                                                    class="ax-thumb-ph"
                                                    aria-hidden="true"
                                                >
                                                    <span>{id || "arXiv"}</span>
                                                </div>
                                            }
                                        >
                                            <img
                                                class="ax-thumb"
                                                data-src={
                                                    obs
                                                        ? p.image_url
                                                        : undefined
                                                }
                                                src={
                                                    obs
                                                        ? undefined
                                                        : p.image_url
                                                }
                                                ref={(el) => {
                                                    if (
                                                        el.complete &&
                                                        el.naturalWidth > 0
                                                    ) {
                                                        el.style.opacity = "1";
                                                    }
                                                    if (obs) {
                                                        obs.observe(el);
                                                        onCleanup(() =>
                                                            obs.unobserve(el),
                                                        );
                                                    }
                                                }}
                                                alt=""
                                                loading={
                                                    eager ? "eager" : undefined
                                                }
                                                decoding="async"
                                                fetchpriority={
                                                    eager ? "high" : "low"
                                                }
                                                onLoad={(e) => {
                                                    e.currentTarget.style.opacity =
                                                        "1";
                                                }}
                                                onError={() => {
                                                    setImgFailed(true);
                                                }}
                                            />
                                        </Show>
                                        <div class="ax-card-head">
                                            <span class="ax-rank">
                                                {String(i() + 1).padStart(
                                                    2,
                                                    "0",
                                                )}
                                            </span>
                                            <h3 class="ax-card-title">
                                                {p.title}
                                            </h3>
                                        </div>
                                        <Show when={cardDesc(p)}>
                                            <p class="ax-card-desc">
                                                {cardDesc(p)}
                                            </p>
                                        </Show>
                                    </a>
                                    <div class="ax-card-foot">
                                        <span class="muted ax-meta">
                                            {meta()}
                                        </span>
                                        <Show when={id}>
                                            <span class="ax-foot-actions">
                                                <RefTaskChip
                                                    arxivId={id}
                                                    onTranslate={() =>
                                                        navigate(
                                                            hrefOf({
                                                                page: "home",
                                                                arxivId: id,
                                                            }),
                                                        )
                                                    }
                                                />
                                                <a
                                                    class="ax-link"
                                                    href={`https://www.alphaxiv.org/abs/${id}`}
                                                    target="_blank"
                                                    rel="noopener"
                                                >
                                                    alphaXiv ↗
                                                </a>
                                            </span>
                                        </Show>
                                    </div>
                                </article>
                            );
                        }}
                    </For>
                    {/* 首屏满格骨架 / 翻页尾部骨架——空态文案让位骨架防双闪 */}
                    <Show when={loading() && !papers().length}>
                        <SkelCards n={density() * 2} />
                    </Show>
                    <Show when={loading() && page() > 0 && papers().length > 0}>
                        <SkelCards n={density()} />
                    </Show>
                </div>
                <Show when={!papers().length && !loading() && !failed()}>
                    <p class="disc-empty muted">{t.discover.empty}</p>
                </Show>
                <div class="disc-more">
                    <Show when={papers().length > 0 && failed() && !loading()}>
                        <div class="disc-fail">
                            <p class="form-error">{t.discover.failed}</p>
                            <button
                                type="button"
                                class="btn-ghost"
                                onClick={() => void fetchPage(page() + 1)}
                            >
                                {t.discover.retry}
                            </button>
                        </div>
                    </Show>
                    <Show
                        when={
                            !failed() &&
                            !endFeed() &&
                            papers().length > 0 &&
                            !loading()
                        }
                    >
                        <button
                            type="button"
                            class="btn-ghost"
                            onClick={() => void fetchPage(page() + 1)}
                        >
                            {t.discover.loadMore}
                        </button>
                    </Show>
                </div>
            </Show>
        </main>
    );
}
