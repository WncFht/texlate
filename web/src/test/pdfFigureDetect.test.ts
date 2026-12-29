// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import {
    detectFiguresFromOpList,
    detectPageFigures,
    readCachedOpList,
    type OpListLike,
    type ViewportLike,
} from "../reader/pdf/pdfFigureDetect";
import {
    detachCanvasBlender,
    patchPdfPage,
    setCanvasRenderOptions,
} from "../reader/pdf/pdfTheme";
import { paperTheme } from "../theme/preferences";

const OP = {
    save: 10,
    restore: 11,
    transform: 12,
    stroke: 20,
    fill: 22,
    endPath: 28,
    paintFormBegin: 74,
    paintFormEnd: 75,
    beginGroup: 76,
    endGroup: 77,
    paintImageMask: 83,
    paintImage: 85,
    paintInlineImage: 86,
    paintImageRepeat: 88,
    constructPath: 91,
} as const;

const PAGE_W = 600;
const PAGE_H = 800;

function makeViewport(rotation: 0 | 90 | 180 | 270 = 0): ViewportLike {
    let transform: number[];
    let width = PAGE_W;
    let height = PAGE_H;
    switch (rotation) {
        case 0:
            transform = [1, 0, 0, -1, 0, PAGE_H];
            break;
        case 90:
            transform = [0, 1, 1, 0, 0, 0];
            width = PAGE_H;
            height = PAGE_W;
            break;
        case 180:
            transform = [-1, 0, 0, 1, PAGE_W, 0];
            break;
        case 270:
            transform = [0, -1, -1, 0, PAGE_H, PAGE_W];
            width = PAGE_H;
            height = PAGE_W;
            break;
    }
    return {
        width,
        height,
        transform,
    };
}

function makeFakeCtx(width = 300, height = 200) {
    let fillStyle: string | CanvasGradient | CanvasPattern = "#000000";
    let strokeStyle: string | CanvasGradient | CanvasPattern = "#000000";
    const drawImage = vi.fn();
    const ctx = {
        canvas: { width, height },
        globalAlpha: 1,
        globalCompositeOperation: "source-over",
        lineWidth: 1,
        get fillStyle() {
            return fillStyle;
        },
        set fillStyle(v: string | CanvasGradient | CanvasPattern) {
            fillStyle = v;
        },
        get strokeStyle() {
            return strokeStyle;
        },
        set strokeStyle(v: string | CanvasGradient | CanvasPattern) {
            strokeStyle = v;
        },
        getTransform: () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }),
        save: vi.fn(),
        restore: vi.fn(),
        fill: vi.fn(),
        fillRect: vi.fn(),
        stroke: vi.fn(),
        strokeRect: vi.fn(),
        fillText: vi.fn(),
        drawImage,
        beginPath: vi.fn(),
        moveTo: vi.fn(),
        lineTo: vi.fn(),
        rect: vi.fn(),
        bezierCurveTo: vi.fn(),
        quadraticCurveTo: vi.fn(),
        arc: vi.fn(),
        measureText: vi.fn(() => ({
            width: 10,
            actualBoundingBoxAscent: 8,
            actualBoundingBoxDescent: 2,
        })),
        getImageData: vi.fn(() => ({
            data: new Uint8ClampedArray([255, 255, 255, 255]),
            width: 1,
            height: 1,
        })),
    };
    return { ctx: ctx as unknown as CanvasRenderingContext2D, drawImage };
}

describe("pdfFigureDetect", () => {
    it("detects raster XObjects (image, inline image, mask) in normalized [0,1] coords", () => {
        const opList: OpListLike = {
            fnArray: [
                OP.save,
                OP.transform,
                OP.paintImage,
                OP.restore,
                OP.save,
                OP.transform,
                OP.paintInlineImage,
                OP.restore,
                OP.save,
                OP.transform,
                OP.paintImageMask,
                OP.restore,
                // Tiny icon below threshold -> ignored
                OP.save,
                OP.transform,
                OP.paintImage,
                OP.restore,
            ],
            argsArray: [
                [],
                [200, 0, 0, 120, 100, 500],
                ["img_1", 400, 240],
                [],
                [],
                [150, 0, 0, 80, 100, 300],
                [{}],
                [],
                [],
                [120, 0, 0, 60, 320, 300],
                [{}],
                [],
                [],
                [16, 0, 0, 16, 10, 10],
                ["icon_1", 16, 16],
                [],
            ],
        };

        const boxes = detectFiguresFromOpList(opList, makeViewport(0));
        expect(boxes).toHaveLength(3);
        expect(boxes[0]!.kind).toBe("raster");
        expect(boxes[0]!.x0).toBeCloseTo(100 / PAGE_W, 4);
        expect(boxes[0]!.x1).toBeCloseTo(300 / PAGE_W, 4);
        // PDF y=[500, 620] -> viewport y=[180, 300]
        expect(boxes[0]!.y0).toBeCloseTo(180 / PAGE_H, 4);
        expect(boxes[0]!.y1).toBeCloseTo(300 / PAGE_H, 4);
        expect(boxes[1]!.kind).toBe("raster");
        expect(boxes[2]!.kind).toBe("raster");
    });

    it("detects paintImageXObjectRepeat as union of all placed tiles", () => {
        const opList: OpListLike = {
            fnArray: [OP.paintImageRepeat],
            argsArray: [["tile", 40, 30, [50, 400, 150, 400, 250, 460]]],
        };

        const boxes = detectFiguresFromOpList(opList, makeViewport(0));
        expect(boxes).toHaveLength(1);
        expect(boxes[0]).toMatchObject({ kind: "raster" });
        expect(boxes[0]!.x0).toBeCloseTo(50 / PAGE_W, 4);
        expect(boxes[0]!.x1).toBeCloseTo(290 / PAGE_W, 4);
        // PDF y=[400, 490] -> viewport y=[310, 400]
        expect(boxes[0]!.y0).toBeCloseTo(310 / PAGE_H, 4);
        expect(boxes[0]!.y1).toBeCloseTo(400 / PAGE_H, 4);
    });

    it("handles Form XObject with /Group bbox (skips children) and without /Group (direct bbox vs descend)", () => {
        const opList: OpListLike = {
            fnArray: [
                // 1) Form wrapped with beginGroup bbox -> emitted as "form", child raster skipped
                OP.beginGroup,
                OP.paintFormBegin,
                OP.save,
                OP.transform,
                OP.paintImage,
                OP.restore,
                OP.paintFormEnd,
                OP.endGroup,
                // 2) Form without beginGroup, direct bbox -> emitted as "form", child skipped
                OP.paintFormBegin,
                OP.paintImage,
                OP.paintFormEnd,
                // 3) Oversized Form without /Group (area >= 72% page) -> descends into child raster
                OP.paintFormBegin,
                OP.save,
                OP.transform,
                OP.paintImage,
                OP.restore,
                OP.paintFormEnd,
            ],
            argsArray: [
                [{ bbox: [0, 0, 200, 100] }],
                [[1, 0, 0, 1, 50, 600], null],
                [],
                [100, 0, 0, 60, 10, 10],
                ["child_inside_group", 100, 60],
                [],
                [],
                [],
                [
                    [1, 0, 0, 1, 300, 600],
                    [0, 0, 180, 100],
                ],
                ["child_ignored", 180, 100],
                [],
                [
                    [1, 0, 0, 1, 0, 0],
                    [0, 0, 590, 790],
                ],
                [],
                [160, 0, 0, 100, 100, 200],
                ["child_descended", 160, 100],
                [],
                [],
            ],
        };

        const boxes = detectFiguresFromOpList(opList, makeViewport(0));
        expect(boxes).toHaveLength(3);
        expect(boxes[0]!.kind).toBe("form");
        expect(boxes[0]!.x0).toBeCloseTo(50 / PAGE_W, 4);
        expect(boxes[0]!.x1).toBeCloseTo(250 / PAGE_W, 4);
        expect(boxes[1]!.kind).toBe("form");
        expect(boxes[1]!.x0).toBeCloseTo(300 / PAGE_W, 4);
        expect(boxes[1]!.x1).toBeCloseTo(480 / PAGE_W, 4);
        expect(boxes[2]!.kind).toBe("raster");
        expect(boxes[2]!.x0).toBeCloseTo(100 / PAGE_W, 4);
        expect(boxes[2]!.y0).toBeCloseTo(500 / PAGE_H, 4);
    });

    it("excludes endPath(28) clips, enforces opCount >= 6, clusters vectors, and ignores full-page frames", () => {
        const fnArray: number[] = [];
        const argsArray: unknown[] = [];
        // 10 endPath(28) clipping paths in a figure-sized area -> must NOT form a vector cluster
        for (let i = 0; i < 10; i++) {
            fnArray.push(OP.constructPath);
            argsArray.push([
                OP.endPath,
                [],
                [50, 500 + i * 10, 250, 520 + i * 10],
            ]);
        }
        // Only 5 paint ops in another area -> rejected by opCount >= 6
        for (let i = 0; i < 5; i++) {
            fnArray.push(OP.constructPath);
            argsArray.push([
                OP.stroke,
                [],
                [320, 520 + i * 16, 480, 530 + i * 16],
            ]);
        }
        // 6 paint ops spanning a chart region (>= 1.5% page area) -> accepted as "vector"
        for (let i = 0; i < 6; i++) {
            fnArray.push(OP.constructPath);
            argsArray.push([
                i % 2 === 0 ? OP.stroke : OP.fill,
                [],
                [120, 180 + i * 18, 340, 200 + i * 18],
            ]);
        }
        // Full-page border frame -> rejected
        for (let i = 0; i < 8; i++) {
            fnArray.push(OP.constructPath);
            argsArray.push([OP.stroke, [], [10, 10, 590, 790]]);
        }

        const boxes = detectFiguresFromOpList(
            { fnArray, argsArray },
            makeViewport(0),
        );
        expect(boxes).toHaveLength(1);
        expect(boxes[0]!.kind).toBe("vector");
        expect(boxes[0]!.x0).toBeCloseTo(120 / PAGE_W, 4);
        expect(boxes[0]!.x1).toBeCloseTo(340 / PAGE_W, 4);
        // PDF y=[180, 290] -> viewport y=[510, 620]
        expect(boxes[0]!.y0).toBeCloseTo(510 / PAGE_H, 4);
        expect(boxes[0]!.y1).toBeCloseTo(620 / PAGE_H, 4);
    });

    it("respects maxOps budget by keeping raster/form boxes and skipping vector clustering", () => {
        const fnArray: number[] = [
            OP.save,
            OP.transform,
            OP.paintImage,
            OP.restore,
        ];
        const argsArray: unknown[] = [
            [],
            [200, 0, 0, 120, 80, 520],
            ["fig_img", 200, 120],
            [],
        ];
        for (let i = 0; i < 20; i++) {
            fnArray.push(OP.constructPath);
            argsArray.push([
                OP.stroke,
                [],
                [120, 180 + i * 6, 320, 190 + i * 6],
            ]);
        }

        const boxes = detectFiguresFromOpList(
            { fnArray, argsArray },
            makeViewport(0),
            { maxOps: 10 },
        );
        expect(boxes).toHaveLength(1);
        expect(boxes[0]!.kind).toBe("raster");
    });

    it("normalizes coordinates across /Rotate 90/180/270 and supports convertToViewportRectangle", () => {
        const opList: OpListLike = {
            fnArray: [OP.save, OP.transform, OP.paintImage, OP.restore],
            argsArray: [[], [200, 0, 0, 100, 50, 100], ["img", 200, 100], []],
        };

        // /Rotate 90: viewport width=800, height=600, transform=[0, 1, 1, 0, 0, 0]
        // PDF [50, 100, 250, 200] -> viewport x=[100, 200], y=[50, 250]
        const r90 = detectFiguresFromOpList(opList, makeViewport(90));
        expect(r90).toHaveLength(1);
        expect(r90[0]!.x0).toBeCloseTo(100 / 800, 4);
        expect(r90[0]!.x1).toBeCloseTo(200 / 800, 4);
        expect(r90[0]!.y0).toBeCloseTo(50 / 600, 4);
        expect(r90[0]!.y1).toBeCloseTo(250 / 600, 4);

        // /Rotate 180: viewport width=600, height=800, transform=[-1, 0, 0, 1, 600, 0]
        // PDF [50, 100, 250, 200] -> viewport x=[350, 550], y=[100, 200]
        const r180 = detectFiguresFromOpList(opList, makeViewport(180));
        expect(r180).toHaveLength(1);
        expect(r180[0]!.x0).toBeCloseTo(350 / 600, 4);
        expect(r180[0]!.x1).toBeCloseTo(550 / 600, 4);
        expect(r180[0]!.y0).toBeCloseTo(100 / 800, 4);
        expect(r180[0]!.y1).toBeCloseTo(200 / 800, 4);

        // /Rotate 270: viewport width=800, height=600, transform=[0, -1, -1, 0, 800, 600]
        // PDF [50, 100, 250, 200] -> viewport x=[600, 700], y=[350, 550]
        const r270 = detectFiguresFromOpList(opList, makeViewport(270));
        expect(r270).toHaveLength(1);
        expect(r270[0]!.x0).toBeCloseTo(600 / 800, 4);
        expect(r270[0]!.x1).toBeCloseTo(700 / 800, 4);
        expect(r270[0]!.y0).toBeCloseTo(350 / 600, 4);
        expect(r270[0]!.y1).toBeCloseTo(550 / 600, 4);

        // Mock viewport providing convertToViewportRectangle
        const convertToViewportRectangle = vi.fn((r: number[]) => [
            r[0]!,
            PAGE_H - r[3]!,
            r[2]!,
            PAGE_H - r[1]!,
        ]);
        const rCustom = detectFiguresFromOpList(opList, {
            width: PAGE_W,
            height: PAGE_H,
            convertToViewportRectangle,
        });
        expect(convertToViewportRectangle).toHaveBeenCalledTimes(1);
        expect(rCustom[0]!.y0).toBeCloseTo(600 / PAGE_H, 4);
        expect(rCustom[0]!.y1).toBeCloseTo(700 / PAGE_H, 4);
    });

    it("readCachedOpList matches finished DISPLAY|ANNOTATIONS_FORMS only and makes zero worker calls", async () => {
        const readyOp: OpListLike = {
            fnArray: [OP.save, OP.transform, OP.paintImage, OP.restore],
            argsArray: [[], [200, 0, 0, 120, 50, 500], ["im", 200, 120], []],
            lastChunk: true,
        };
        const getOperatorList = vi.fn(async () => readyOp);

        const wrongIntent = {
            _intentStates: new Map([["2__", { operatorList: readyOp }]]),
            getViewport: () => makeViewport(0),
            getOperatorList,
        };
        expect(readCachedOpList(wrongIntent)).toBeNull();
        expect(await detectPageFigures(wrongIntent)).toEqual([]);
        expect(getOperatorList).not.toHaveBeenCalled();

        const unfinished = {
            _intentStates: new Map([
                ["18__", { operatorList: { ...readyOp, lastChunk: false } }],
            ]),
            getViewport: () => makeViewport(0),
            getOperatorList,
        };
        expect(readCachedOpList(unfinished)).toBeNull();

        const finished = {
            _intentStates: new Map([["18__h", { operatorList: readyOp }]]),
            getViewport: () => makeViewport(0),
            getOperatorList,
        };
        expect(readCachedOpList(finished)).toBe(readyOp);
        const found = await detectPageFigures(finished);
        expect(found).toHaveLength(1);
        expect(getOperatorList).not.toHaveBeenCalled();

        // Single-flight allowFetch fallback when cache misses
        let resolveOp!: (v: OpListLike) => void;
        const lazyFetch = vi.fn(
            () =>
                new Promise<OpListLike>((res) => {
                    resolveOp = res;
                }),
        );
        const coldPage = {
            getViewport: () => makeViewport(0),
            getOperatorList: lazyFetch,
        };
        const p1 = detectPageFigures(coldPage, { allowFetch: true });
        const p2 = detectPageFigures(coldPage, { allowFetch: true });
        expect(lazyFetch).toHaveBeenCalledTimes(1);
        resolveOp(readyOp);
        const [b1, b2] = await Promise.all([p1, p2]);
        expect(b1).toHaveLength(1);
        expect(b2).toEqual(b1);
    });
});

describe("setCanvasRenderOptions (pdfTheme)", () => {
    afterEach(() => {
        paperTheme.set("none");
        vi.restoreAllMocks();
    });

    it("skipBlender bypasses Blender and pageSize prevents entirePage false inversion on cropped canvas", () => {
        const scratchCtx = {
            clearRect: vi.fn(),
            drawImage: vi.fn(),
            getImageData: vi.fn(
                (_x: number, _y: number, w: number, h: number) => {
                    // Use 3+ bright distinct colors so non-entirePage images take "overlay"
                    // (no putImageData), while entirePage falsely triggers "invert" (putImageData).
                    const data = new Uint8ClampedArray(w * h * 4).fill(255);
                    data[0] = 240;
                    data[1] = 220;
                    data[2] = 220;
                    data[4] = 220;
                    data[5] = 240;
                    data[6] = 220;
                    data[8] = 220;
                    data[9] = 220;
                    data[10] = 240;
                    return { data, width: w, height: h };
                },
            ),
            putImageData: vi.fn(),
        };
        const origCreate = document.createElement.bind(document);
        vi.spyOn(document, "createElement").mockImplementation(
            (tag: string) => {
                const el = origCreate(tag);
                if (tag === "canvas") {
                    vi.spyOn(
                        el as HTMLCanvasElement,
                        "getContext",
                    ).mockReturnValue(
                        scratchCtx as unknown as CanvasRenderingContext2D,
                    );
                }
                return el;
            },
        );

        paperTheme.set("dark");
        const { ctx, drawImage } = makeFakeCtx(300, 200);
        const pg = { render: vi.fn((_p: unknown) => undefined) };
        patchPdfPage(pg);

        // 0) Sanity check: without pageSize, cropped 300x200 image hits entirePage -> invert
        pg.render({
            canvasContext: ctx,
            viewport: { width: 300, height: 200 },
        });
        ctx.drawImage(
            { width: 300, height: 200 } as HTMLCanvasElement,
            0,
            0,
            300,
            200,
        );
        expect(scratchCtx.putImageData).toHaveBeenCalledTimes(1);

        // 1) Cropped canvas (300x200) with full pageSize (1200x1600): must NOT trigger entirePage invert
        scratchCtx.putImageData.mockClear();
        setCanvasRenderOptions(ctx, {
            skipBlender: false,
            pageSize: { width: 1200, height: 1600 },
        });
        pg.render({
            canvasContext: ctx,
            viewport: { width: 300, height: 200 },
        });
        ctx.drawImage(
            { width: 300, height: 200 } as HTMLCanvasElement,
            0,
            0,
            300,
            200,
        );
        expect(scratchCtx.putImageData).not.toHaveBeenCalled();

        // 2) Same cropped canvas with skipBlender: true -> detaches Blender, calls raw drawImage directly
        setCanvasRenderOptions(ctx, { skipBlender: true });
        pg.render({
            canvasContext: ctx,
            viewport: { width: 300, height: 200 },
        });
        drawImage.mockClear();
        ctx.drawImage(
            { width: 300, height: 200 } as HTMLCanvasElement,
            0,
            0,
            300,
            200,
        );
        expect(drawImage).toHaveBeenCalledTimes(1);
        expect(scratchCtx.putImageData).not.toHaveBeenCalled();

        setCanvasRenderOptions(ctx, null);
        detachCanvasBlender(ctx);
    });
});
