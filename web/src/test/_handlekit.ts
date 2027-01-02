// _handlekit —— PdfPaneHandle / HtmlPaneHandle 测试桩工厂。
// 新增 handle 成员只改这一处，避免各测试手抄整份接口字面量。

import type { HtmlPaneHandle, PdfPaneHandle } from "../reader/panes/handles";
import type { Pos } from "../reader/logic/alignment";
import type { PdfDestIndex } from "../reader/pdf/pdfDestIndex";

const ZERO_POS: Pos = { page: 1, fraction: 0 };

export function stubDestIndex(): PdfDestIndex {
    return {
        destNames: new Set(),
        destSites: new Map(),
        destPos: new Map(),
        destPoint: new Map(),
        seqPageMap: new Map(),
        version: () => 0,
        allAnnotScanned: () => false,
        scanWindow: () => {},
        scanPage: async () => {},
        resolveDest: async () => null,
        ensureAllPages: async () => {},
        ensureAllDestPoints: async () => {},
        extractSiteContexts: async (sites) => sites.map(() => null),
        abort: () => {},
    };
}

/** 未挂载（el: null）的 PdfPaneHandle 测试桩，over 覆盖任意成员。 */
export function stubPdfHandle(
    over: Partial<PdfPaneHandle> = {},
): PdfPaneHandle {
    return {
        kind: "pdf",
        side: "original",
        el: null,
        pages: () => [],
        capture: () => ({ ...ZERO_POS }),
        jump: () => {},
        scrollTopFor: () => null,
        session: null,
        destIndex: stubDestIndex(),
        numPages: () => 0,
        pageNumber: () => 1,
        gotoPage: () => {},
        setScaleValue: () => {},
        setScale: () => {},
        syncLayout: () => false,
        goToDest: () => {},
        mirrorDest: async () => null,
        resolveDestPos: async () => null,
        dests: () => new Set(),
        seqPage: () => null,
        posAtPoint: () => null,
        flashAtPos: () => [],
        flashDest: () => {},
        destHotAt: () => null,
        destAtPoint: () => null,
        openUsagesFor: () => false,
        armInspect: () => {},
        ...over,
    };
}

/** 未挂载（el/bodyEl: null）的 HtmlPaneHandle 测试桩，over 覆盖任意成员。 */
export function stubHtmlHandle(
    over: Partial<HtmlPaneHandle> = {},
): HtmlPaneHandle {
    return {
        kind: "html",
        side: "translated",
        el: null,
        bodyEl: null,
        pages: () => [],
        capture: () => ({ ...ZERO_POS }),
        jump: () => {},
        scrollTopFor: () => null,
        mirrorDest: () => null,
        ...over,
    };
}
