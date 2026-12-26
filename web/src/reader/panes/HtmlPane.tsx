// HtmlPane —— 降级视图（MinerU markdown / 编译失败但译文在库）。
// P0 #4 重构：
//   - 单段重译统一托管给 readerStore.retranslateChunk(seq)（经 onRetranslate prop 注入），
//     由 store 负责 try/finally pending 清理 + 原子更新 dual.chunks；
//   - 本组件响应 props.chunks 变化按 seq diff 局部原位重绘变动段，无需 btn.click() DOM hack；
//   - 独立挂载（未注入 onRetranslate 的单测）保留轻量 try/finally 兜底。

import {
    createEffect,
    createMemo,
    createSignal,
    onCleanup,
    onMount,
    Show,
    untrack,
} from "solid-js";

import type { DocId, Pos } from "../logic/alignment";
import {
    chunkSideText,
    chunkUntranslated,
    escapeHtml,
    finishChunk,
    loadMdLibs,
    PH_TOKEN_RX,
    type MdLibs,
} from "../logic/markdown";
import { CHUNK_WINDOW } from "../logic/chunkPoll";
import {
    bindChunkGeom,
    forEachSliced,
    makeChunkPaneHandle,
    onPaneScroll,
    type ChunkPaneHandle,
} from "../logic/sync";
import {
    attachUsages,
    citeKeys,
    maskedSentenceAt,
    usageDestOf,
    usageEntryFromCiteMap,
    zhTokenSentence,
    type CiteOccurrence,
    type CiteUsageMap,
    type UsageDest,
    type UsageEntry,
    type UsageSite,
    type UsagesCtl,
    type UsagesOpen,
    type UsagesSource,
} from "../cite/usages";
import UsagesCard from "../cards/UsagesCard";
import { pollChunkRetranslate } from "../state/terminalActions";
import { api, apiErrText, type DualChunk } from "../../api/client";
import { colonJoin, t } from "../../i18n";

const RETX_POLL_MS = 2000;
const RETX_MAX_POLLS = 30;
const RETX_TOAST_MS = 4500;

const BIBITEM_VAL_RX = /^\\bibitem\b/;
const BIBITEM_KEY_RX = /\\bibitem\s*(?:\[[^\]]*\]\s*)?\{([^}]*)\}/;

interface ChunkCiteEntry {
    bucket: string;
    citeNums: number[];
    hasTokens: boolean;
    occs: CiteOccurrence[];
    bibs: Array<{
        key: string;
        at: { seq: number; charOff: number; enLen: number };
    }>;
}

const chunkCiteCache = new WeakMap<DualChunk, ChunkCiteEntry>();

function parseChunkCite(c: DualChunk): ChunkCiteEntry {
    const ph = c.ph ?? {};
    const en = c.en ?? "";
    const seq = Number(c.seq);
    const bucket = c.src_file ?? "";
    const citeNums: number[] = [];
    const occs: CiteOccurrence[] = [];
    const bibs: ChunkCiteEntry["bibs"] = [];
    let hasTokens = false;

    for (const m of en.matchAll(PH_TOKEN_RX)) {
        const tokName = `[[${m[1]}_${m[2]}]]`;
        const body = ph[tokName];
        if (m[1] === "CITE") {
            hasTokens = true;
            citeNums.push(Number(m[2]));
            const keys = body != null ? citeKeys(body) : [];
            const sent = maskedSentenceAt(en, ph, m.index, m.index + m[0].length);
            occs.push({
                seq,
                charOff: m.index,
                enLen: en.length,
                keys,
                text: sent?.text ?? null,
                zhText: zhTokenSentence(c.zh, ph, tokName),
                chunk: c,
            });
        } else if (m[1] === "BIB" && body != null) {
            if (!BIBITEM_VAL_RX.test(body.trim())) continue;
            const km = BIBITEM_KEY_RX.exec(body.trim());
            if (km) {
                bibs.push({
                    key: km[1]!.trim(),
                    at: { seq, charOff: m.index, enLen: en.length },
                });
            }
        }
    }

    return { bucket, citeNums, hasTokens, occs, bibs };
}

/**
 * 基于 WeakMap<DualChunk, ChunkCiteEntry> 的引用位点索引构建：
 * 单段重译仅替换变动段对象引用，未变动段直接命中缓存，避免整本 500 段重复正则扫描。
 */
export function buildCiteUsageMapCached(
    chunks: readonly DualChunk[],
    parser: (c: DualChunk) => ChunkCiteEntry = parseChunkCite,
): CiteUsageMap {
    const byKey = new Map<string, CiteOccurrence[]>();
    const bibAt = new Map<
        string,
        { seq: number; charOff: number; enLen: number }
    >();
    const buckets = new Map<string, number[]>();
    let hasTokens = false;

    for (const c of chunks) {
        let entry = chunkCiteCache.get(c);
        if (!entry) {
            entry = parser(c);
            chunkCiteCache.set(c, entry);
        }
        if (entry.hasTokens) hasTokens = true;
        if (entry.citeNums.length) {
            let ns = buckets.get(entry.bucket);
            if (!ns) {
                ns = [];
                buckets.set(entry.bucket, ns);
            }
            ns.push(...entry.citeNums);
        }
        for (const occ of entry.occs) {
            for (const k of occ.keys) {
                let arr = byKey.get(k);
                if (!arr) {
                    arr = [];
                    byKey.set(k, arr);
                }
                if (
                    !arr.some(
                        (o) => o.seq === occ.seq && o.charOff === occ.charOff,
                    )
                ) {
                    arr.push(occ);
                }
            }
        }
        for (const b of entry.bibs) {
            bibAt.set(b.key, b.at);
        }
    }

    let keyReliable = true;
    for (const ns of buckets.values()) {
        for (let i = 1; i < ns.length; i++) {
            if (ns[i]! <= ns[i - 1]!) {
                keyReliable = false;
                break;
            }
        }
        if (!keyReliable) break;
    }

    return { byKey, bibAt, keyReliable, hasTokens };
}

export interface HtmlPaneHandle extends ChunkPaneHandle {
    bodyEl(): HTMLElement;
    openUsagesFor?(
        target: Element | string | null,
        anchor?: Element | null,
    ): boolean;
    usageIndex?(): UsagesSource | undefined;
    mirrorDest?(dest: unknown): { pre: Pos; post: Pos } | null;
    escOpen?(layer: string): boolean;
    escClose?(layer: string): void;
    inspectAt?(x: number, y: number): boolean;
    inspectDestAt?(x: number, y: number): { dest: unknown } | null;
}

interface Props {
    side: DocId;
    chunks: DualChunk[];
    taskId?: string;
    canRetranslate?: boolean;
    /** 宿主 readerStore.retranslateChunk(seq) —— 单段重译唯一主路 */
    onRetranslate?(seq: number): Promise<void> | void;
    /** 宿主响应式 pending 查询器（由 readerStore.isRetxPending 注入） */
    isRetxPending?(seq: number): boolean;
    active?: boolean;
    onReady?(h: HtmlPaneHandle): void;
    onDispose?(h: HtmlPaneHandle): void;
    onActivate?(): void;
    onScroll?(): void;
    onNavBegin?(): void;
    onDestJump?(dest: unknown, pre: Pos, post: Pos): void;
}

export default function HtmlPane(props: Props) {
    let scrollEl!: HTMLDivElement;
    let bodyEl!: HTMLDivElement;
    const [ready, setReady] = createSignal(false);
    const geom = bindChunkGeom(
        () => scrollEl,
        () => bodyEl,
    );

    let libs: MdLibs | null = null;
    const renderedSnap = new Map<number, { zh?: string; status?: string }>();
    const localPending = new Set<number>();
    const [localTick, setLocalTick] = createSignal(0);
    const [note, setNote] = createSignal("");
    let noteTimer = 0;

    const isPending = (seq: number): boolean => {
        localTick();
        return (props.isRetxPending?.(seq) ?? false) || localPending.has(seq);
    };

    const handle = makeChunkPaneHandle({
        side: untrack(() => props.side),
        scroller: () => scrollEl,
        body: () => bodyEl,
        geom,
    }) as HtmlPaneHandle;
    handle.bodyEl = () => bodyEl;

    const [ucard, setUcard] = createSignal<UsagesOpen | null>(null);
    let usagesCtl: UsagesCtl | null = null;
    const citeMap = createMemo(() => buildCiteUsageMapCached(props.chunks));
    const seqIndex = new Map<number, number>();

    const bareKey = (id: string): string => id.replace(/^(?:cite|bib)\./, "");
    const bibAnchorEl = (key: string): HTMLElement | null =>
        bodyEl.querySelector<HTMLElement>(
            `[data-bib-key="${key.replace(/(["\\])/g, "\\$1")}"]`,
        );

    const usageEntryFor = (
        key: string,
        anchor: HTMLElement | null,
    ): UsageEntry | undefined => {
        const cm = citeMap();
        if (!cm.byKey.has(key) && !cm.bibAt.has(key)) return undefined;
        const base = (anchor?.textContent ?? "").trim() || key;
        const label = cm.keyReliable ? base : `${base} · ${t.usages.degraded}`;
        const e = usageEntryFromCiteMap(cm, key, label);
        if (anchor) e.target.el = anchor;
        return e;
    };

    const usageSrc: UsagesSource = {
        forEl(el) {
            const anchor = el?.closest?.("[data-bib-key]") ?? null;
            if (!(anchor instanceof HTMLElement)) return undefined;
            const key = anchor.getAttribute("data-bib-key") ?? "";
            if (!key) return undefined;
            return usageEntryFor(key, anchor);
        },
        forId(id) {
            const key = bareKey(id);
            return usageEntryFor(key, bibAnchorEl(key));
        },
    };

    const jumpSeq = (
        seq: number | null,
        fraction: number,
    ): { pre: Pos; post: Pos } | null => {
        const idx = seq != null ? seqIndex.get(seq) : undefined;
        if (idx == null) return null;
        const pre = handle.capture();
        handle.jump({ page: idx + 1, fraction });
        return { pre, post: handle.capture() };
    };

    const jumpToUsage = (site: UsageSite) => {
        const a = site.anchors[0];
        const seq = site.seq ?? a?.seq ?? null;
        if (seq == null || !seqIndex.has(seq)) return;
        const pre = handle.capture();
        props.onNavBegin?.();
        usagesCtl?.close();
        handle.jump({
            page: (seqIndex.get(seq) ?? 0) + 1,
            fraction: site.fraction ?? 0,
        });
        const post = handle.capture();
        props.onDestJump?.(usageDestOf(site), pre, post);
    };

    const jumpToTarget = () => {
        const u = ucard();
        const el = u?.entry.target.el;
        if (!u || !(el instanceof HTMLElement) || !el.isConnected) return;
        const pre = handle.capture();
        props.onNavBegin?.();
        usagesCtl?.close();
        const sr = scrollEl.getBoundingClientRect();
        scrollEl.scrollTop += el.getBoundingClientRect().top - sr.top - 12;
        const post = handle.capture();
        props.onDestJump?.(u.entry.target.id, pre, post);
    };

    // eslint-disable-next-line solid/reactivity -- 命令式 handle 槽
    handle.escOpen = (l) => l === "cite" && ucard() != null;
    handle.escClose = (l) => {
        if (l === "cite") usagesCtl?.close(true);
    };
    handle.openUsagesFor = (target, anchor) =>
        usagesCtl?.openFor(target, anchor) ?? false;
    // eslint-disable-next-line solid/reactivity -- 命令式 handle 槽
    handle.usageIndex = () => (citeMap().hasTokens ? usageSrc : undefined);
    // eslint-disable-next-line solid/reactivity -- 命令式 handle 槽
    handle.mirrorDest = (dest) => {
        const cm = citeMap();
        const d = dest as UsageDest | string;
        if (typeof d === "string") {
            const at = cm.bibAt.get(bareKey(d));
            return at
                ? jumpSeq(at.seq, at.enLen > 0 ? at.charOff / at.enLen : 0)
                : null;
        }
        if (d && d.u === 1 && typeof d.id === "string") {
            const key = bareKey(d.id);
            const occs = cm.byKey.get(key) ?? [];
            const occ = occs[d.ord ?? 0] ?? occs[0];
            if (occ)
                return jumpSeq(
                    occ.seq,
                    occ.enLen > 0 ? occ.charOff / occ.enLen : 0,
                );
            const at = cm.bibAt.get(key);
            if (at)
                return jumpSeq(
                    at.seq,
                    at.enLen > 0 ? at.charOff / at.enLen : 0,
                );
        }
        return null;
    };

    handle.inspectAt = (x, y) => {
        const el = bodyEl.ownerDocument.elementFromPoint(x, y);
        if (!el || !bodyEl.contains(el)) return false;
        const cr = el.closest<HTMLElement>(".cite-ref");
        if (cr) {
            const key = (cr.getAttribute("data-key") ?? "")
                .split(",")[0]
                ?.trim();
            return key ? (usagesCtl?.openFor(key, cr) ?? false) : false;
        }
        if (el.closest("[data-bib-key]"))
            return usagesCtl?.openFor(el, el) ?? false;
        return false;
    };
    handle.inspectDestAt = (x, y) => {
        const el = bodyEl.ownerDocument.elementFromPoint(x, y);
        if (!el || !bodyEl.contains(el)) return null;
        const cr = el.closest<HTMLElement>(".cite-ref, [data-bib-key]");
        if (!cr) return null;
        const key = (
            cr.getAttribute("data-key") ??
            cr.getAttribute("data-bib-key") ??
            ""
        )
            .split(",")[0]
            ?.trim();
        return key ? { dest: { u: 1, id: key } satisfies UsageDest } : null;
    };

    const armUsageTargets = (root: HTMLElement) => {
        usagesCtl?.armTargets(root);
        for (const el of root.querySelectorAll<HTMLElement>(".bib-anchor")) {
            if (el.tabIndex < 0) el.tabIndex = 0;
            el.classList.add("insp-t");
        }
    };

    const showNote = (msg: string) => {
        setNote(msg);
        window.clearTimeout(noteTimer);
        noteTimer = window.setTimeout(() => setNote(""), RETX_TOAST_MS);
    };

    const seqAttr = (seq: number): string =>
        Number.isInteger(seq) ? String(seq) : escapeHtml(String(seq));

    const sectionHtml = (c: DualChunk): string => {
        const md = chunkSideText(c, props.side);
        const inner = libs ? libs.mdToHtml(md) : `<p>${escapeHtml(md)}</p>`;
        let s = `<section class="chunk" data-chunk="${seqAttr(c.seq)}">`;
        if (props.side === "translated" && chunkUntranslated(c))
            s += `<span class="chunk-badge">${escapeHtml(t.live.untranslated)}</span>`;
        if (props.canRetranslate && props.taskId && Number.isInteger(c.seq)) {
            const busy = isPending(c.seq);
            s += `<button type="button" class="chunk-retx" data-retx="${seqAttr(c.seq)}" title="${escapeHtml(t.live.retranslate)}"${busy ? " disabled" : ""}>${escapeHtml(busy ? t.live.retranslating : t.live.retranslate)}</button>`;
        }
        return `${s}${inner}</section>`;
    };

    const repaintChunk = (c: DualChunk) => {
        const sec = bodyEl.querySelector(`section[data-chunk="${c.seq}"]`);
        if (!sec) return;
        const tmp = document.createElement("div");
        tmp.innerHTML = sectionHtml(c);
        const fresh = tmp.firstElementChild as HTMLElement | null;
        if (!fresh) return;
        sec.replaceWith(fresh);
        finishChunk(fresh, libs, c.ph);
        armUsageTargets(fresh);
        renderedSnap.set(c.seq, { zh: c.zh, status: c.status });
        geom.invalidate();
    };

    /** 独立挂载时的轻量重译兜底（复用 pollChunkRetranslate，零重复轮询逻辑） */
    const retranslateStandalone = async (seq: number) => {
        const taskId = props.taskId;
        if (!taskId || isPending(seq)) return;
        localPending.add(seq);
        setLocalTick((n) => n + 1);
        try {
            const cur = props.chunks.find((c) => c.seq === seq);
            const before = renderedSnap.get(seq)?.zh ?? cur?.zh ?? "";
            const row = await pollChunkRetranslate({
                taskId,
                seq,
                prevZh: before,
                prevStatus: renderedSnap.get(seq)?.status ?? cur?.status,
                pollMs: RETX_POLL_MS,
                maxPolls: RETX_MAX_POLLS,
                alive: () => !disposed,
                fetchRow: async () => {
                    const direct = (
                        await api.taskChunks(taskId, seq, 1)
                    ).chunks.find((r) => r.seq === seq);
                    if (direct) return direct;
                    return (
                        await api.taskChunks(taskId, 0, CHUNK_WINDOW)
                    ).chunks.find((r) => r.seq === seq);
                },
            });
            if (disposed) return;
            if (row) {
                repaintChunk({
                    ...(cur ?? { seq }),
                    zh: row.zh,
                    status: row.status,
                });
                showNote(t.live.retxDone);
            } else {
                showNote(t.live.retxTimeout);
            }
        } catch (e) {
            if (!disposed) showNote(colonJoin(t.live.retxFail, apiErrText(e)));
        } finally {
            localPending.delete(seq);
            if (!disposed) setLocalTick((n) => n + 1);
        }
    };

    const onBodyClick = (e: MouseEvent) => {
        const btn = (e.target as HTMLElement).closest<HTMLButtonElement>(
            ".chunk-retx",
        );
        if (!btn || btn.disabled) return;
        const seq = Number(btn.dataset.retx);
        if (!Number.isInteger(seq)) return;
        if (props.onRetranslate) void props.onRetranslate(seq);
        else void retranslateStandalone(seq);
    };

    // 响应 readerStore 原子更新 dual.chunks → 仅重绘 zh/status 变化的段
    createEffect(() => {
        const list = props.chunks;
        if (!ready() || disposed) return;
        for (const c of list) {
            const prev = renderedSnap.get(c.seq);
            if (prev && (prev.zh !== c.zh || prev.status !== c.status)) {
                repaintChunk(c);
            }
        }
    });

    // 同步按钮 pending 禁用态（宿主 isRetxPending 或 localPending）
    createEffect(() => {
        localTick();
        if (!ready() || disposed) return;
        for (const btn of bodyEl.querySelectorAll<HTMLButtonElement>(
            "button.chunk-retx",
        )) {
            const seq = Number(btn.dataset.retx);
            if (!Number.isInteger(seq)) continue;
            const busy =
                (props.isRetxPending?.(seq) ?? false) || localPending.has(seq);
            btn.disabled = busy;
            btn.textContent = busy ? t.live.retranslating : t.live.retranslate;
        }
    });

    let disposed = false;
    onMount(async () => {
        usagesCtl = attachUsages(
            { el: scrollEl, bodyEl: () => bodyEl },
            {
                source: () => (citeMap().hasTokens ? usageSrc : undefined),
                pairIndex: () => undefined,
                open: (p) => setUcard(p),
                close: () => setUcard(null),
            },
        );
        libs = await loadMdLibs().catch(() => null);
        if (disposed) return;
        const initChunks = untrack(() => props.chunks);
        if (!initChunks.length) {
            bodyEl.innerHTML = `<p class="chunk-empty">${t.reader.chunkEmpty}</p>`;
        } else {
            const tmp = document.createElement("div");
            await forEachSliced(
                initChunks,
                (c) => {
                    tmp.innerHTML = sectionHtml(c);
                    const sec = tmp.firstElementChild as HTMLElement | null;
                    if (sec) {
                        finishChunk(sec, libs, c.ph);
                        bodyEl.append(sec);
                        if (Number.isInteger(c.seq)) {
                            renderedSnap.set(c.seq, {
                                zh: c.zh,
                                status: c.status,
                            });
                        }
                    }
                },
                () => disposed,
            );
            if (disposed) return;
        }
        bodyEl.addEventListener("click", onBodyClick);
        seqIndex.clear();
        bodyEl
            .querySelectorAll<HTMLElement>("[data-chunk]")
            .forEach((el, i) => {
                const n = Number(el.getAttribute("data-chunk"));
                if (Number.isInteger(n)) seqIndex.set(n, i);
            });
        armUsageTargets(bodyEl);
        geom.rebind();
        setReady(true);
        props.onReady?.(handle);
    });
    onCleanup(() => {
        disposed = true;
        window.clearTimeout(noteTimer);
        bodyEl.removeEventListener("click", onBodyClick);
        usagesCtl?.dispose();
        usagesCtl = null;
        geom.dispose();
        props.onDispose?.(handle);
    });

    createEffect(() => {
        onPaneScroll(scrollEl, () => props.onScroll?.());
    });

    return (
        <div
            ref={(el) => (scrollEl = el)}
            class="pane pane-html"
            tabindex="0"
            classList={{ active: !!props.active }}
            data-side={props.side}
            onPointerDown={() => props.onActivate?.()}
        >
            <div ref={(el) => (bodyEl = el)} class="pane-html-body" />
            <div
                class="pane-toast"
                classList={{ show: !!note() }}
                role="status"
            >
                {note()}
            </div>
            <Show when={!ready()}>
                <div class="pane-veil">
                    <div
                        class="spinner"
                        role="status"
                        aria-label={t.pane.loading}
                    />
                </div>
            </Show>
            <Show when={ucard()} keyed>
                {(u) => (
                    <UsagesCard
                        rect={u.rect}
                        entry={u.entry}
                        onCardEnter={() => usagesCtl?.cardEnter()}
                        onCardLeave={() => usagesCtl?.cardLeave()}
                        onJump={(s) => jumpToUsage(s)}
                        onJumpTarget={jumpToTarget}
                    />
                )}
            </Show>
        </div>
    );
}
