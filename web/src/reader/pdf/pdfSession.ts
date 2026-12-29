/**
 * 基于 pdfjs-dist@6.3 的 PDF 文档会话层：封装 PDFViewer、链接与查找服务
 * 以及完整生命周期销毁。
 */

import { createSignal, untrack } from "solid-js";
import {
    AnnotationEditorType,
    getDocument,
    GlobalWorkerOptions,
    normalizeUnicode,
    PDFDateString,
    PDFWorker,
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

import {
    applyPdfTheme,
    patchPdfDocument,
    patchPdfPage,
    type PdfDocPatchLike,
    type PdfPageRenderLike,
    type PdfThemeTarget,
} from "./pdfTheme";
import type { PageSizeInfo } from "../logic/paneUtils";

// 模块顶层一次性配置 workerSrc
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
    /** 与 PDF.js TextLayerBuilder 写入剪贴板的纯文本规则一致。 */
    normalizeSelectionText(text: string): string;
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
    applyScale(v: string): void;
    setScaleValue(v: string): void;
    setScale(v: number): void;
    openOrDownloadData(data: Uint8Array, filename: string): void;
    saveAnnotated(filename: string): Promise<void>;
    applyTheme(): void;
    pageDiv(page: number): HTMLElement | undefined;
    pageViews(): PdfPageViewLike[];
    /** 首屏第 1 页渲染完成信号（pdf.js 未暴露该属性时立即 resolve） */
    whenFirstPageRendered(): Promise<unknown>;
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

let sharedWorker: PDFWorker | null = null;
let workerRefs = 0;

function acquirePdfWorker(): PDFWorker {
    if (!sharedWorker) sharedWorker = new PDFWorker();
    workerRefs++;
    return sharedWorker;
}

function releasePdfWorker(): void {
    if (workerRefs <= 0) return;
    if (--workerRefs > 0 || !sharedWorker) return;
    const w = sharedWorker;
    sharedWorker = null;
    try {
        w.destroy();
    } catch {
        /* ignore */
    }
}

export function createPdfSession(opts: {
    url: string;
    container: HTMLDivElement;
    viewerEl: HTMLDivElement;
    onReady?(doc: PDFDocumentProxy): void;
}): PdfSession {
    const ac = new AbortController();
    const eventBus = new EventBus();
    const linkService = new PDFLinkService({
        eventBus,
        ignoreDestinationZoom: true,
        externalLinkTarget: 2, // LinkTarget.BLANK
        externalLinkRel: "noopener noreferrer",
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

    let disposed = false;
    let loadingTask: PDFDocumentLoadingTask | null = null;
    let downloadInfoPromise: Promise<number | undefined> | null = null;
    let annotStorageRef:
        | { onAnnotationEditor: ((type: string | null) => void) | null }
        | undefined;
    let annotCb: ((type: string | null) => void) | null = null;

    const pageViews = (): PdfPageViewLike[] =>
        ((viewer as unknown as { _pages?: PdfPageViewLike[] })._pages ??
            []) as PdfPageViewLike[];

    const pageDiv = (page: number): HTMLElement | undefined =>
        pageViews()[page - 1]?.div;

    const whenFirstPageRendered = (): Promise<unknown> =>
        (viewer as unknown as { onePageRendered?: Promise<unknown> | null })
            .onePageRendered ?? Promise.resolve();

    // setDocument 返回时页面节点可能还未创建，等 PDF.js 建好页面后再通知窗格接管布局与位置恢复。
    const onPagesInit = () => {
        const doc = untrack(docSig);
        if (disposed || !doc || untrack(loaded)) return;
        setLoaded(true);
        opts.onReady?.(doc);
    };
    const onPageChanging = (e: { pageNumber?: number }) => {
        if (typeof e?.pageNumber === "number") setPageNumber(e.pageNumber);
    };
    const onEditorModeChanged = (e: { mode?: number }) => {
        if (typeof e?.mode === "number") setEditorMode(e.mode);
    };

    eventBus.on("pagesinit", onPagesInit);
    eventBus.on("pagechanging", onPageChanging);
    eventBus.on("annotationeditormodechanged", onEditorModeChanged);

    const onLoadError = (err: unknown) => {
        if (!disposed)
            setError(err instanceof Error ? err.message : String(err));
    };

    const worker = acquirePdfWorker();
    loadingTask = getDocument({
        url: opts.url,
        worker,
        enableHWA: true,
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
            void viewer.pagesPromise?.catch(onLoadError);
            linkService.setDocument(pdfDocument, null);
            for (const v of pageViews()) {
                if (v?.pdfPage) patchPdfPage(v.pdfPage);
            }

            // 监听批注存储状态（保存带批注副本按钮开关）
            const storage = pdfDocument.annotationStorage as unknown as
                | {
                      onAnnotationEditor:
                          ((type: string | null) => void) | null;
                  }
                | undefined;
            if (storage) {
                annotStorageRef = storage;
                annotCb = (type: string | null) => setHasAnnot(type !== null);
                storage.onAnnotationEditor = annotCb;
            }

            // 大纲/附件/元数据延后至首屏第 1 页渲染完成后再拉取，避免抢占首屏解码与绘制
            const loadDeferredMeta = () => {
                if (disposed) return;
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
            };
            void whenFirstPageRendered().then(
                loadDeferredMeta,
                () => undefined,
            );
        })
        .catch(onLoadError);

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

    return {
        eventBus,
        linkService,
        findController,
        downloadManager,
        viewer,
        normalizeSelectionText: (text) =>
            normalizeUnicode(text).replaceAll("\0", ""),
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
        applyScale(v: string) {
            if (disposed || !loaded()) return;
            if (v.endsWith("%")) {
                const pct = Number(v.slice(0, -1));
                if (Number.isFinite(pct) && pct > 0) {
                    viewer.currentScale = pct / 100;
                    return;
                }
                viewer.currentScaleValue = "page-width";
                return;
            }
            viewer.currentScaleValue = v;
        },
        setScaleValue(v: string) {
            if (!loaded()) return;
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
        pageDiv,
        pageViews,
        whenFirstPageRendered,
        dispose() {
            if (disposed) return;
            disposed = true;
            ac.abort();
            eventBus.off("pagesinit", onPagesInit);
            eventBus.off("pagechanging", onPageChanging);
            eventBus.off("annotationeditormodechanged", onEditorModeChanged);
            if (
                annotStorageRef &&
                annotCb &&
                annotStorageRef.onAnnotationEditor === annotCb
            ) {
                annotStorageRef.onAnnotationEditor = null;
            }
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
                findController.setDocument(null as unknown as PDFDocumentProxy);
            } catch {
                /* ignore */
            }
            if (loadingTask) {
                const task = loadingTask;
                loadingTask = null;
                void task
                    .destroy()
                    .catch(() => undefined)
                    .finally(releasePdfWorker);
            } else {
                releasePdfWorker();
            }
        },
    };
}
