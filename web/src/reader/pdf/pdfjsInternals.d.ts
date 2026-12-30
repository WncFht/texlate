// Centralized declarations for pdfjs-dist@6.3 runtime internals used by TeXlate.
// Keeps internal property access in one auditable place instead of scattered `as unknown as` casts.

import type { PDFDocumentProxy } from "pdfjs-dist";
import type { PdfPageRenderLike } from "./pdfTheme";
import type { LightboxPdfPage } from "../panes/FigureLightbox";

export interface PdfPageViewInternal {
    div?: HTMLElement;
    pdfPage?: PdfPageRenderLike & LightboxPdfPage;
    canvas?: HTMLCanvasElement | null;
    reset?(opts?: Record<string, boolean>): void;
}

declare module "pdfjs-dist" {
    interface PDFPageProxy {
        readonly view?: number[];
    }
}

declare module "pdfjs-dist/web/pdf_viewer.mjs" {
    interface PDFViewer {
        _pages?: PdfPageViewInternal[];
        onePageRendered?: Promise<unknown> | null;
        defaultRenderingQueue?: boolean;
        update(): void;
        setDocument(pdfDocument: PDFDocumentProxy | null): void;
    }
    interface PDFFindController {
        setDocument(pdfDocument: PDFDocumentProxy | null): void;
    }
    interface PDFLinkService {
        _ignoreDestinationZoom?: boolean;
    }
}
