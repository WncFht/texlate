/**
 * 基于 pdfjs-dist@6.3 的 PDF 文档会话层：封装 PDFViewer、链接与查找服务、
 * 文本层标记内容索引（pageMarkedMap）以及完整生命周期销毁。
 */

import { createSignal } from "solid-js";
import {
    AnnotationEditorType,
    getDocument,
    GlobalWorkerOptions,
    PDFDateString,
    type PDFDocumentLoadingTask,
    type PDFDocumentProxy,
} from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import {
    DownloadManager,
    EventBus,
    PDFFindController,
    PDFLinkService,
    PDFViewer,
} from "pdfjs-dist/web/pdf_viewer.mjs";

import { MARKED_SEL, seqOfMarkedSpan } from "./pdfSeq";
import {
    applyPdfTheme,
    patchPdfDocument,
    patchPdfPage,
    type PdfDocPatchLike,
    type PdfPageRenderLike,
    type PdfThemeTarget,
} from "./pdfTheme";
import type { PageSizeInfo } from "../logic/paneUtils";

// 模块顶层一次性配置 workerSrc（pdfjs-dist 唯一来源，零多副本）
GlobalWorkerOptions.workerSrc = workerUrl;

export interface PdfOutlineNode {
    title: string;
    bold?: boolean;
    italic?: boolean;
    color?: Uint8ClampedArray;
    dest?: string | unknown[] | null;
    url?: string | null;
    items?: PdfOutlineNode[];
}

export interface PdfAttachmentItem {
    filename: string;
    content: Uint8Array;
}

export interface PdfDocMeta {
    filename?: string;
    title?: string;
    author?: string;
    subject?: string;
    keywords?: string;
    creator?: string;
    producer?: string;
    version?: string;
    filesize?: number;
    isLinearized?: boolean;
    creationDate?: Date | null;
    modificationDate?: Date | null;
    pageSize?: PageSizeInfo | null;
}

export interface PdfPageViewLike {
    div?: HTMLElement;
    pdfPage?: PdfPageRenderLike;
    canvas?: HTMLCanvasElement | null;
    reset?(opts?: Record<string, boolean>): void;
}

export interface PdfSession {
    readonly eventBus: EventBus;
    readonly linkService: PDFLinkService;
    readonly findController: PDFFindController;
    readonly downloadManager: DownloadManager;
    readonly viewer: PDFViewer;
    document(): PDFDocumentProxy | null;
    loaded(): boolean;
    error(): string | null;
    numPages(): number;
    pageNumber(): number;
    meta(): PdfDocMeta;
    /** 懒加载 PDF 文件字节数并写入 meta().filesize，避免打开文档时挂起下载承诺 */
    ensureDownloadInfo(): Promise<number | undefined>;
    outline(): PdfOutlineNode[] | null;
    attachments(): PdfAttachmentItem[];
    annotationEditorMode(): number;
    setAnnotationEditorMode(mode: number): void;
    hasAnnot(): boolean;
    /** 每次主题重渲递增，供缩略图条等订阅重绘 */
    themeEpoch(): number;
    gotoPage(n: number): void;
    setScaleValue(v: string): void;
    setScale(v: number): void;
    openOrDownloadData(data: Uint8Array, filename: string): void;
    saveAnnotated(filename: string): Promise<void>;
    applyTheme(): void;
    /** O(1) 跨全部已渲染页（按页码升序）取某 seq 的全部 span.markedContent */
    seqEls(seq: number): HTMLElement[];
    /** 等待指定页文本层渲染完成（已就绪立即返回 true；超时或销毁返回 false） */
    waitForPageTextLayer(page: number, timeoutMs?: number): Promise<boolean>;
    pageDiv(page: number): HTMLElement | undefined;
    pageViews(): PdfPageViewLike[];
    dispose(): void;
}

function parsePageSize(wPt: number, hPt: number): PageSizeInfo {
    // 72pt = 1in = 25.4mm
    const mmW = (wPt / 72) * 25.4;
    const mmH = (hPt / 72) * 25.4;
    const isPortrait = hPt >= wPt;
    const [short, long] = isPortrait ? [mmW, mmH] : [mmH, mmW];
    let name: string | undefined;
    if (Math.abs(short - 210) < 3 && Math.abs(long - 297) < 3) name = "A4";
    else if (Math.abs(short - 215.9) < 3 && Math.abs(long - 279.4) < 3)
        name = "Letter";
    return {
        width: mmW.toFixed(0),
        height: mmH.toFixed(0),
        unit: "mm",
        name,
        orientation: isPortrait ? "portrait" : "landscape",
    };
}

function filenameFromUrl(url: string): string {
    try {
        const clean = url.split(/[?#]/)[0] ?? "";
        const base = clean.split("/").pop() ?? "";
        return decodeURIComponent(base) || "document.pdf";
    } catch {
        return "document.pdf";
    }
}

const isRelativeFitScale = (v: string): boolean =>
    v === "page-width" || v === "page-fit" || v === "auto";

export function createPdfSession(opts: {
    url: string;
    container: HTMLDivElement;
    viewerEl: HTMLDivElement;
    /** 静态缩放值或实时缩放 getter（pagesinit 时按当前保存/选中值恢复，避免回退 page-width） */
    scaleValue?: string | (() => string);
    onReady?(doc: PDFDocumentProxy): void;
}): PdfSession {
    const ac = new AbortController();
    const eventBus = new EventBus();
    const linkService = new PDFLinkService({
        eventBus,
        ignoreDestinationZoom: true,
    });
    const findController = new PDFFindController({ eventBus, linkService });
    const downloadManager = new DownloadManager();

    // pdfjs-dist 6.3 PDFViewer 支持 abortSignal（清理内部 ResizeObserver + watchScroll）
    // 且必须 disable enableDetailCanvas 防止 6.3 双 canvas 混色闪烁
    const viewer = new PDFViewer({
        container: opts.container,
        viewer: opts.viewerEl,
        eventBus,
        linkService,
        findController,
        downloadManager,
        enableDetailCanvas: false,
        annotationEditorMode: AnnotationEditorType.NONE,
        abortSignal: ac.signal,
    } as ConstructorParameters<typeof PDFViewer>[0] & {
        abortSignal?: AbortSignal;
    });

    linkService.setViewer(viewer);

    const [docSig, setDocSig] = createSignal<PDFDocumentProxy | null>(null);
    const [loaded, setLoaded] = createSignal(false);
    const [error, setError] = createSignal<string | null>(null);
    const [numPages, setNumPages] = createSignal(0);
    const [pageNumber, setPageNumber] = createSignal(1);
    const [meta, setMeta] = createSignal<PdfDocMeta>({
        filename: filenameFromUrl(opts.url),
    });
    const [outline, setOutline] = createSignal<PdfOutlineNode[] | null>(null);
    const [attachments, setAttachments] = createSignal<PdfAttachmentItem[]>([]);
    const [editorMode, setEditorMode] = createSignal<number>(
        AnnotationEditorType.NONE,
    );
    const [hasAnnot, setHasAnnot] = createSignal(false);
    const [themeEpoch, setThemeEpoch] = createSignal(0);

    // 每页 markedContent 索引：pageNumber → (seq → HTMLElement[])
    // textlayerrendered 时建/刷新单页，pagesdestroy 清空，seqEls O(renderedPages) 升序聚合
    const pageMarkedMap = new Map<number, Map<number, HTMLElement[]>>();
    // 仅记录已完成 textlayerrendered（且 indexPageMarks 已落盘）的页码，避免中间态 textLayer span 误判就绪
    const renderedTextPages = new Set<number>();
    const renderedPageDivs = new Map<number, HTMLElement>();
    const textLayerWaiters = new Set<() => void>();
    let disposed = false;
    let loadingTask: PDFDocumentLoadingTask | null = null;
    let downloadInfoPromise: Promise<number | undefined> | null = null;
    let annotStorageRef:
        | { onAnnotationEditor: ((type: string | null) => void) | null }
        | undefined;
    let annotCb: ((type: string | null) => void) | null = null;

    const indexPageMarks = (pageNum: number, sourceEl?: HTMLElement | null) => {
        const div = sourceEl ?? pageDiv(pageNum);
        if (!div) return;
        const perSeq = new Map<number, HTMLElement[]>();
        for (const sp of div.querySelectorAll<HTMLElement>(MARKED_SEL)) {
            const seq = seqOfMarkedSpan(sp);
            if (seq == null) continue;
            let list = perSeq.get(seq);
            if (!list) {
                list = [];
                perSeq.set(seq, list);
            }
            list.push(sp);
        }
        if (perSeq.size) pageMarkedMap.set(pageNum, perSeq);
        else pageMarkedMap.delete(pageNum);
    };

    const pruneDetachedMarks = () => {
        for (const [pageNum, perSeq] of pageMarkedMap) {
            const firstEl = perSeq.values().next().value?.[0];
            if (!firstEl || !firstEl.isConnected) {
                pageMarkedMap.delete(pageNum);
                renderedTextPages.delete(pageNum);
                renderedPageDivs.delete(pageNum);
            }
        }
        for (const pageNum of [...renderedTextPages]) {
            const div = renderedPageDivs.get(pageNum) ?? pageDiv(pageNum);
            if (!div) continue;
            if (
                !div.isConnected ||
                (!pageMarkedMap.has(pageNum) &&
                    !div.querySelector(".textLayer span"))
            ) {
                renderedTextPages.delete(pageNum);
                renderedPageDivs.delete(pageNum);
            }
        }
    };

    const pageViews = (): PdfPageViewLike[] =>
        ((viewer as unknown as { _pages?: PdfPageViewLike[] })._pages ??
            []) as PdfPageViewLike[];

    const pageDiv = (page: number): HTMLElement | undefined =>
        pageViews()[page - 1]?.div;

    const seqEls = (seq: number): HTMLElement[] => {
        if (!pageMarkedMap.size) return [];
        const pages = [...pageMarkedMap.keys()].sort((a, b) => a - b);
        const out: HTMLElement[] = [];
        for (const p of pages) {
            const arr = pageMarkedMap.get(p)?.get(seq);
            if (!arr?.length) continue;
            for (const el of arr) {
                if (el.isConnected) out.push(el);
            }
        }
        return out;
    };

    const onPagesInit = () => {
        if (disposed) return;
        const sv =
            (typeof opts.scaleValue === "function"
                ? opts.scaleValue()
                : opts.scaleValue) || "page-width";
        if (sv.endsWith("%")) {
            const pct = Number(sv.slice(0, -1));
            if (Number.isFinite(pct) && pct > 0) {
                viewer.currentScale = pct / 100;
                return;
            }
            if (opts.container.clientWidth <= 0) return;
            viewer.currentScaleValue = "page-width";
            return;
        }
        // 容器处于隐藏态（clientWidth <= 0）时跳过相对适配缩放，留待可见首帧由 ResizeObserver 补算
        if (isRelativeFitScale(sv) && opts.container.clientWidth <= 0) return;
        viewer.currentScaleValue = sv;
    };
    const onPageChanging = (e: { pageNumber?: number }) => {
        if (typeof e?.pageNumber === "number") setPageNumber(e.pageNumber);
        pruneDetachedMarks();
    };
    const onTextLayerRendered = (e: {
        pageNumber?: number;
        source?: { div?: HTMLElement };
    }) => {
        if (typeof e?.pageNumber === "number") {
            const div = e.source?.div ?? pageDiv(e.pageNumber) ?? null;
            indexPageMarks(e.pageNumber, div);
            renderedTextPages.add(e.pageNumber);
            if (div) renderedPageDivs.set(e.pageNumber, div);
        }
        pruneDetachedMarks();
    };
    const onPagesDestroy = () => {
        pageMarkedMap.clear();
        renderedTextPages.clear();
        renderedPageDivs.clear();
    };
    const onEditorModeChanged = (e: { mode?: number }) => {
        if (typeof e?.mode === "number") setEditorMode(e.mode);
    };

    eventBus.on("pagesinit", onPagesInit);
    eventBus.on("pagechanging", onPageChanging);
    eventBus.on("textlayerrendered", onTextLayerRendered);
    eventBus.on("pagesdestroy", onPagesDestroy);
    eventBus.on("annotationeditormodechanged", onEditorModeChanged);

    // 异步装载 PDF 文档
    loadingTask = getDocument({
        url: opts.url,
        cMapUrl: "/pdfjs/cmaps/",
        cMapPacked: true,
        standardFontDataUrl: "/pdfjs/standard_fonts/",
        wasmUrl: "/pdfjs/wasm/",
    });

    void loadingTask.promise
        .then(async (pdfDocument) => {
            if (disposed) {
                void loadingTask?.destroy().catch(() => undefined);
                return;
            }
            patchPdfDocument(pdfDocument as unknown as PdfDocPatchLike);
            setDocSig(pdfDocument);
            setNumPages(pdfDocument.numPages);
            viewer.setDocument(pdfDocument);
            linkService.setDocument(pdfDocument, null);
            findController.setDocument(pdfDocument);
            for (const v of pageViews()) {
                if (v?.pdfPage) patchPdfPage(v.pdfPage);
            }

            // 监听批注存储状态（保存带批注副本按钮开关）
            const storage = pdfDocument.annotationStorage as unknown as
                | {
                      onAnnotationEditor:
                          | ((type: string | null) => void)
                          | null;
                  }
                | undefined;
            if (storage) {
                annotStorageRef = storage;
                annotCb = (type: string | null) => setHasAnnot(type !== null);
                storage.onAnnotationEditor = annotCb;
            }

            setLoaded(true);
            opts.onReady?.(pdfDocument);

            // 后台拉取大纲/附件/元数据（不阻塞首屏就绪；filesize 延后至 ensureDownloadInfo 按需获取）
            void Promise.allSettled([
                pdfDocument.getOutline(),
                pdfDocument.getAttachments(),
                pdfDocument.getMetadata(),
                pdfDocument.getPage(1),
            ]).then(([olRes, attRes, metaRes, p1Res]) => {
                if (disposed) return;
                if (olRes.status === "fulfilled" && olRes.value) {
                    setOutline(olRes.value as unknown as PdfOutlineNode[]);
                }
                if (attRes.status === "fulfilled" && attRes.value) {
                    const raw = attRes.value as unknown;
                    const list = (
                        raw instanceof Map
                            ? [...raw.values()]
                            : Object.values(
                                  raw as Record<string, PdfAttachmentItem>,
                              )
                    ) as PdfAttachmentItem[];
                    setAttachments(list);
                }
                const nextMeta: PdfDocMeta = {
                    filename: filenameFromUrl(opts.url),
                };
                if (metaRes.status === "fulfilled" && metaRes.value) {
                    const info = (metaRes.value.info ?? {}) as Record<
                        string,
                        unknown
                    >;
                    const str = (k: string) =>
                        typeof info[k] === "string" && info[k].trim()
                            ? (info[k] as string).trim()
                            : undefined;
                    nextMeta.title = str("Title");
                    nextMeta.author = str("Author");
                    nextMeta.subject = str("Subject");
                    nextMeta.keywords = str("Keywords");
                    nextMeta.creator = str("Creator");
                    nextMeta.producer = str("Producer");
                    nextMeta.version = str("PDFFormatVersion");
                    nextMeta.isLinearized =
                        typeof info.IsLinearized === "boolean"
                            ? info.IsLinearized
                            : undefined;
                    const cDate = str("CreationDate");
                    const mDate = str("ModDate");
                    nextMeta.creationDate = cDate
                        ? PDFDateString.toDateObject(cDate)
                        : null;
                    nextMeta.modificationDate = mDate
                        ? PDFDateString.toDateObject(mDate)
                        : null;
                }
                if (p1Res.status === "fulfilled" && p1Res.value) {
                    const vp = p1Res.value.getViewport({ scale: 1 });
                    nextMeta.pageSize = parsePageSize(vp.width, vp.height);
                }
                setMeta((prev) =>
                    prev.filesize != null
                        ? { ...nextMeta, filesize: prev.filesize }
                        : nextMeta,
                );
            });
        })
        .catch((err) => {
            if (disposed) return;
            const msg = err instanceof Error ? err.message : String(err);
            setError(msg);
        });

    const themeTarget: PdfThemeTarget = {
        get document() {
            return docSig() as unknown as PdfDocPatchLike | null;
        },
        get viewer() {
            return viewer as unknown as PdfThemeTarget["viewer"];
        },
        onThemeChanged() {
            setThemeEpoch((n) => n + 1);
        },
    };

    const ensureDownloadInfo = (): Promise<number | undefined> => {
        if (disposed) return Promise.resolve(undefined);
        const cur = meta().filesize;
        if (typeof cur === "number") return Promise.resolve(cur);
        const doc = docSig();
        if (!doc) return Promise.resolve(undefined);
        if (!downloadInfoPromise) {
            downloadInfoPromise = doc
                .getDownloadInfo()
                .then((dl) => {
                    if (disposed || !dl) return undefined;
                    setMeta((prev) => ({ ...prev, filesize: dl.length }));
                    return dl.length;
                })
                .catch(() => {
                    downloadInfoPromise = null;
                    return undefined;
                });
        }
        return downloadInfoPromise;
    };

    const hasPageTextLayer = (page: number): boolean => {
        if (!renderedTextPages.has(page)) return false;
        const marked = pageMarkedMap.get(page);
        if (marked) {
            for (const arr of marked.values()) {
                if (arr.some((el) => el.isConnected)) return true;
            }
            return false;
        }
        const div = renderedPageDivs.get(page) ?? pageDiv(page);
        if (!div) return true;
        return div.isConnected && !!div.querySelector(".textLayer span");
    };

    const waitForPageTextLayer = (
        page: number,
        timeoutMs = 1500,
    ): Promise<boolean> => {
        if (disposed) return Promise.resolve(false);
        if (hasPageTextLayer(page)) return Promise.resolve(true);
        if (timeoutMs <= 0) return Promise.resolve(false);
        return new Promise<boolean>((resolve) => {
            let done = false;
            const finish = (ok: boolean) => {
                if (done) return;
                done = true;
                window.clearTimeout(tid);
                eventBus.off("textlayerrendered", onRendered);
                textLayerWaiters.delete(onDispose);
                resolve(ok);
            };
            // onTextLayerRendered 已在初始化阶段注册，故此处回调触发时 indexPageMarks 已落盘
            const onRendered = (e: { pageNumber?: number }) => {
                if (e?.pageNumber === page) finish(true);
            };
            const onDispose = () => finish(false);
            const tid = window.setTimeout(() => finish(false), timeoutMs);
            textLayerWaiters.add(onDispose);
            eventBus.on("textlayerrendered", onRendered);
        });
    };

    return {
        eventBus,
        linkService,
        findController,
        downloadManager,
        viewer,
        document: docSig,
        loaded,
        error,
        numPages,
        pageNumber,
        meta,
        ensureDownloadInfo,
        outline,
        attachments,
        annotationEditorMode: editorMode,
        setAnnotationEditorMode(mode: number) {
            if (!docSig()) return;
            try {
                // pdfjs-dist@6.3 setter 接收对象 { mode }
                (
                    viewer as unknown as {
                        annotationEditorMode: { mode: number };
                    }
                ).annotationEditorMode = { mode };
                setEditorMode(mode);
            } catch {
                /* 编辑器未启用时忽略 */
            }
        },
        hasAnnot,
        themeEpoch,
        gotoPage(n: number) {
            const total = numPages();
            if (!total) return;
            viewer.currentPageNumber = Math.min(Math.max(1, n), total);
        },
        setScaleValue(v: string) {
            if (!loaded()) return;
            if (isRelativeFitScale(v) && opts.container.clientWidth <= 0)
                return;
            viewer.currentScaleValue = v;
        },
        setScale(v: number) {
            if (!loaded() || !(v > 0)) return;
            viewer.currentScale = v;
        },
        openOrDownloadData(data: Uint8Array, filename: string) {
            downloadManager.openOrDownloadData(data, filename);
        },
        async saveAnnotated(filename: string) {
            const d = docSig();
            if (!d) return;
            const data = (await d.saveDocument()).slice(0);
            downloadManager.downloadData(data, filename, "application/pdf");
        },
        applyTheme() {
            applyPdfTheme(themeTarget);
        },
        seqEls,
        waitForPageTextLayer,
        pageDiv,
        pageViews,
        dispose() {
            if (disposed) return;
            disposed = true;
            for (const cancel of [...textLayerWaiters]) cancel();
            textLayerWaiters.clear();
            ac.abort();
            eventBus.off("pagesinit", onPagesInit);
            eventBus.off("pagechanging", onPageChanging);
            eventBus.off("textlayerrendered", onTextLayerRendered);
            eventBus.off("pagesdestroy", onPagesDestroy);
            eventBus.off("annotationeditormodechanged", onEditorModeChanged);
            if (
                annotStorageRef &&
                annotCb &&
                annotStorageRef.onAnnotationEditor === annotCb
            ) {
                annotStorageRef.onAnnotationEditor = null;
            }
            pageMarkedMap.clear();
            renderedTextPages.clear();
            renderedPageDivs.clear();
            try {
                viewer.setDocument(null as unknown as PDFDocumentProxy);
            } catch {
                /* ignore */
            }
            try {
                linkService.setDocument(null, null);
            } catch {
                /* ignore */
            }
            try {
                findController.setDocument(
                    null as unknown as PDFDocumentProxy,
                );
            } catch {
                /* ignore */
            }
            if (loadingTask) {
                void loadingTask.destroy().catch(() => undefined);
                loadingTask = null;
            }
        },
    };
}
