// handles —— 封闭判别联合 AnyHandle（永不抛异常的可空 el / bodyEl）。
// 全阅读器统一以 h.kind === "pdf" | "dom" | "html" 编译期穷尽分发，
// 消除 `"prop" in h` 鸭子探测与吞异常 try/catch。

import type { DocId, Pos } from "../logic/alignment";
import type { NavJumpSource, PageGeom } from "../logic/sync";
import type { UsageIndex, UsagesSource } from "../cite/usages";
import type { PdfDestIndex } from "../pdf/pdfDestIndex";
import type { PdfSentOverlay } from "../pdf/pdfSentOverlay";
import type { PdfSession } from "../pdf/pdfSession";

export type PaneKind = "pdf" | "dom" | "html";

export interface BasePaneHandle {
    readonly kind: PaneKind;
    readonly side: DocId;
    /** 未挂载时返回 null，永不抛异常。 */
    readonly el: HTMLElement | null;
    pages(): PageGeom[];
    capture(scrollTop?: number): Pos;
    jump(pos: Pos, viewportFrac?: number): void;
    scrollTopFor(pos: Pos): number | null;
    gotoPage?(n: number): void;
    inspectAt?(x: number, y: number): boolean;
    inspectDestAt?(x: number, y: number): { dest: unknown } | null;
    openCiteCard?(anchor: Element): boolean;
}

export interface PdfPaneHandle extends BasePaneHandle {
    readonly kind: "pdf";
    readonly session: PdfSession | null;
    readonly sentOverlay?: PdfSentOverlay;
    readonly destIndex: PdfDestIndex;
    numPages(): number;
    pageNumber(): number;
    gotoPage(n: number): void;
    setScaleValue(v: string): void;
    setScale(v: number): void;
    syncLayout(targetPos?: Pos, scaleOverride?: string): boolean;
    goToDest(dest: unknown, source?: NavJumpSource): void;
    mirrorDest(dest: unknown): Promise<{ pre: Pos; post: Pos } | null>;
    resolveDestPos(dest: unknown): Promise<Pos | null>;
    dests(): ReadonlySet<string>;
    seqPage(seq: number): number | null;
    posAtPoint(x: number, y: number): Pos | null;
    flashAtPos(pos: Pos): HTMLElement[];
    flashDest(dest: unknown): void;
    destHotAt(
        x: number,
        y: number,
    ): { dest: string; els: HTMLElement[] } | null;
    destAtPoint(
        x: number,
        y: number,
        tol?: number,
        opts?: { kinds?: ReadonlySet<string>; maxDx?: number },
    ): string | null;
    openUsagesFor(
        target: Element | string | null,
        anchor: Element | null,
        at?: Pick<DOMRect, "left" | "right" | "top" | "bottom">,
    ): boolean;
    armInspect(): void;
}

export interface DomPaneHandle extends BasePaneHandle {
    readonly kind: "dom";
    /** 未挂载时返回 null，永不抛异常。 */
    readonly bodyEl: HTMLElement | null;
    setFontSize?(px: number): void;
    jumpAnchor(id: string): { pre: Pos; post: Pos } | null;
    gotoAnchor(id: string): { pre: Pos; post: Pos } | null;
    mirrorDest(dest: unknown): { pre: Pos; post: Pos } | null;
    openUsagesFor?(
        target: Element | string | null,
        anchor?: Element | null,
    ): boolean;
    usageIndex?(): UsageIndex | undefined;
}

export interface HtmlPaneHandle extends BasePaneHandle {
    readonly kind: "html";
    /** 未挂载时返回 null，永不抛异常。 */
    readonly bodyEl: HTMLElement | null;
    setFontSize?(px: number): void;
    openUsagesFor?(
        target: Element | string | null,
        anchor?: Element | null,
    ): boolean;
    usageIndex?(): UsagesSource | undefined;
    mirrorDest(dest: unknown): { pre: Pos; post: Pos } | null;
}

export type AnyHandle = PdfPaneHandle | DomPaneHandle | HtmlPaneHandle;
