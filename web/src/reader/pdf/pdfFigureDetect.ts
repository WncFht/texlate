/**
 * PDF 页面插图/图表检测：零 worker 调用优先读取已完成的 operatorList 缓存，
 * 使用扁平仿射 CTM 栈与 12pt 粗网格 BFS 聚类，返回归一化 [0, 1] 视口坐标。
 */

export interface FigBox {
    x0: number;
    y0: number;
    x1: number;
    y1: number;
    kind: "raster" | "form" | "vector";
}

export interface OpListLike {
    fnArray: ArrayLike<number>;
    argsArray: ArrayLike<unknown>;
    lastChunk?: boolean;
}

export interface ViewportLike {
    width: number;
    height: number;
    transform?: ArrayLike<number>;
    convertToViewportRectangle?(rect: number[]): number[];
    convertToViewportPoint?(x: number, y: number): number[];
}

export interface PdfPageOpLike {
    getViewport(params: { scale: number }): ViewportLike;
    getOperatorList?(params?: { annotationMode?: number }): Promise<OpListLike>;
    _intentStates?: Map<string, { operatorList?: OpListLike }>;
}

export interface DetectOpts {
    maxOps?: number;
    maxMs?: number;
}

export interface DetectPageOpts extends DetectOpts {
    allowFetch?: boolean;
}

// pdfjs-dist@6.3 OPS 与 RenderingIntentFlag 常量（避免纯逻辑模块依赖 pdfjs-dist 运行时）
const OP_SAVE = 10;
const OP_RESTORE = 11;
const OP_TRANSFORM = 12;
const OP_PAINT_STROKE = 20;
const OP_PAINT_CLOSE_EO_FILL_STROKE = 27;
const OP_PAINT_FORM_BEGIN = 74;
const OP_PAINT_FORM_END = 75;
const OP_BEGIN_GROUP = 76;
const OP_END_GROUP = 77;
const OP_PAINT_IMAGE_MASK = 83;
const OP_PAINT_IMAGE = 85;
const OP_PAINT_INLINE_IMAGE = 86;
const OP_PAINT_IMAGE_REPEAT = 88;
const OP_CONSTRUCT_PATH = 91;

const INTENT_DISPLAY_FORMS = 0x02 | 0x10;
const INTENT_PREFIX = `${INTENT_DISPLAY_FORMS}_`;
const ANNOTATION_MODE_ENABLE_FORMS = 2;

const MAX_CTM_DEPTH = 64;
const DEFAULT_MAX_OPS = 50_000;
const DEFAULT_MAX_MS = 6;
const MIN_FIG_W = 72;
const MIN_FIG_H = 48;
const FORM_MAX_AREA_RATIO = 0.72;
const RASTER_MAX_AREA_RATIO = 0.85;
const VECTOR_MIN_AREA_RATIO = 0.015;
const VECTOR_MAX_AREA_RATIO = 0.78;
const VECTOR_MIN_OPS = 6;
const FRAME_W_RATIO = 0.9;
const FRAME_H_RATIO = 0.85;
const GRID_CELL_PT = 12;
const MERGE_GAP_PT = 4;

const KIND_RANK: Record<FigBox["kind"], number> = {
    raster: 3,
    form: 2,
    vector: 1,
};

interface RawBox {
    x0: number;
    y0: number;
    x1: number;
    y1: number;
    kind: FigBox["kind"];
}

interface GridCell {
    minX: number;
    minY: number;
    maxX: number;
    maxY: number;
    count: number;
}

const isRect4 = (v: unknown): v is ArrayLike<number> =>
    v != null &&
    typeof (v as ArrayLike<number>).length === "number" &&
    (v as ArrayLike<number>).length >= 4 &&
    Number.isFinite((v as ArrayLike<number>)[0]) &&
    Number.isFinite((v as ArrayLike<number>)[1]) &&
    Number.isFinite((v as ArrayLike<number>)[2]) &&
    Number.isFinite((v as ArrayLike<number>)[3]);

const isMat6 = (v: unknown): v is ArrayLike<number> =>
    v != null &&
    typeof (v as ArrayLike<number>).length === "number" &&
    (v as ArrayLike<number>).length >= 6 &&
    Number.isFinite((v as ArrayLike<number>)[0]) &&
    Number.isFinite((v as ArrayLike<number>)[1]) &&
    Number.isFinite((v as ArrayLike<number>)[2]) &&
    Number.isFinite((v as ArrayLike<number>)[3]) &&
    Number.isFinite((v as ArrayLike<number>)[4]) &&
    Number.isFinite((v as ArrayLike<number>)[5]);

const clamp = (v: number, lo: number, hi: number): number =>
    v < lo ? lo : v > hi ? hi : v;

function projectRect(
    rx0: number,
    ry0: number,
    rx1: number,
    ry1: number,
    a: number,
    b: number,
    c: number,
    d: number,
    e: number,
    f: number,
    vp: ViewportLike,
    pageW: number,
    pageH: number,
    out: [number, number, number, number],
    allowDegenerateLine: boolean,
): boolean {
    const x0 = a * rx0 + c * ry0 + e;
    const y0 = b * rx0 + d * ry0 + f;
    const x1 = a * rx1 + c * ry0 + e;
    const y1 = b * rx1 + d * ry0 + f;
    const x2 = a * rx0 + c * ry1 + e;
    const y2 = b * rx0 + d * ry1 + f;
    const x3 = a * rx1 + c * ry1 + e;
    const y3 = b * rx1 + d * ry1 + f;

    const pMinX = Math.min(x0, x1, x2, x3);
    const pMinY = Math.min(y0, y1, y2, y3);
    const pMaxX = Math.max(x0, x1, x2, x3);
    const pMaxY = Math.max(y0, y1, y2, y3);
    if (
        !Number.isFinite(pMinX) ||
        !Number.isFinite(pMinY) ||
        !Number.isFinite(pMaxX) ||
        !Number.isFinite(pMaxY)
    ) {
        return false;
    }

    let vx0: number;
    let vy0: number;
    let vx1: number;
    let vy1: number;
    if (typeof vp.convertToViewportRectangle === "function") {
        const r = vp.convertToViewportRectangle([pMinX, pMinY, pMaxX, pMaxY]);
        vx0 = Math.min(r[0]!, r[2]!);
        vy0 = Math.min(r[1]!, r[3]!);
        vx1 = Math.max(r[0]!, r[2]!);
        vy1 = Math.max(r[1]!, r[3]!);
    } else if (isMat6(vp.transform)) {
        const t = vp.transform;
        const tx0 = t[0]! * pMinX + t[2]! * pMinY + t[4]!;
        const ty0 = t[1]! * pMinX + t[3]! * pMinY + t[5]!;
        const tx1 = t[0]! * pMaxX + t[2]! * pMaxY + t[4]!;
        const ty1 = t[1]! * pMaxX + t[3]! * pMaxY + t[5]!;
        vx0 = Math.min(tx0, tx1);
        vy0 = Math.min(ty0, ty1);
        vx1 = Math.max(tx0, tx1);
        vy1 = Math.max(ty0, ty1);
    } else if (typeof vp.convertToViewportPoint === "function") {
        const p0 = vp.convertToViewportPoint(pMinX, pMinY);
        const p1 = vp.convertToViewportPoint(pMaxX, pMaxY);
        vx0 = Math.min(p0[0]!, p1[0]!);
        vy0 = Math.min(p0[1]!, p1[1]!);
        vx1 = Math.max(p0[0]!, p1[0]!);
        vy1 = Math.max(p0[1]!, p1[1]!);
    } else {
        vx0 = Math.min(pMinX, pMaxX);
        vy0 = Math.min(pageH - pMaxY, pageH - pMinY);
        vx1 = Math.max(pMinX, pMaxX);
        vy1 = Math.max(pageH - pMaxY, pageH - pMinY);
    }

    vx0 = clamp(vx0, 0, pageW);
    vy0 = clamp(vy0, 0, pageH);
    vx1 = clamp(vx1, 0, pageW);
    vy1 = clamp(vy1, 0, pageH);
    if (!allowDegenerateLine && (vx1 <= vx0 || vy1 <= vy0)) return false;
    if (allowDegenerateLine && vx1 <= vx0 && vy1 <= vy0) return false;
    out[0] = vx0;
    out[1] = vy0;
    out[2] = vx1;
    out[3] = vy1;
    return true;
}

/**
 * 只读检索 pdfPage._intentStates 中已完成的 DISPLAY | ANNOTATIONS_FORMS operatorList；
 * 零 worker 调用，结构变更或缺失时返回 null。
 */
export function readCachedOpList(pdfPage: unknown): OpListLike | null {
    try {
        const states = (pdfPage as { _intentStates?: unknown })?._intentStates;
        if (!(states instanceof Map)) return null;
        for (const [key, state] of states) {
            if (typeof key !== "string" || !key.startsWith(INTENT_PREFIX)) {
                continue;
            }
            const opList = (state as { operatorList?: unknown })
                ?.operatorList as OpListLike | undefined;
            if (
                opList &&
                opList.lastChunk === true &&
                opList.fnArray != null &&
                opList.argsArray != null
            ) {
                return opList;
            }
        }
    } catch {
        return null;
    }
    return null;
}

function mergeNearBoxes(boxes: RawBox[], gap: number): RawBox[] {
    const work = boxes.slice();
    let changed = true;
    while (changed) {
        changed = false;
        for (let i = 0; i < work.length; i++) {
            const a = work[i]!;
            for (let j = i + 1; j < work.length; j++) {
                const b = work[j]!;
                if (
                    a.x0 - gap <= b.x1 &&
                    a.x1 + gap >= b.x0 &&
                    a.y0 - gap <= b.y1 &&
                    a.y1 + gap >= b.y0
                ) {
                    work[i] = {
                        x0: Math.min(a.x0, b.x0),
                        y0: Math.min(a.y0, b.y0),
                        x1: Math.max(a.x1, b.x1),
                        y1: Math.max(a.y1, b.y1),
                        kind:
                            KIND_RANK[a.kind] >= KIND_RANK[b.kind]
                                ? a.kind
                                : b.kind,
                    };
                    work.splice(j, 1);
                    changed = true;
                    break;
                }
            }
            if (changed) break;
        }
    }
    return work;
}

function detectFiguresInternal(
    opList: OpListLike,
    viewport1: ViewportLike,
    opts?: DetectOpts,
): { boxes: FigBox[]; truncated: boolean } {
    const pageW = viewport1?.width ?? 0;
    const pageH = viewport1?.height ?? 0;
    if (!(pageW > 0) || !(pageH > 0)) return { boxes: [], truncated: false };
    const pageArea = pageW * pageH;

    const fnArray = opList.fnArray;
    const argsArray = opList.argsArray;
    const len = Math.min(fnArray.length, argsArray.length);
    const maxOps = opts?.maxOps ?? DEFAULT_MAX_OPS;
    const maxMs = opts?.maxMs ?? DEFAULT_MAX_MS;
    const hasClock = typeof performance !== "undefined";
    const deadline = hasClock ? performance.now() + maxMs : Infinity;

    const stack = new Float64Array(MAX_CTM_DEPTH * 6);
    let sp = 0;
    let overflow = 0;
    let ca = 1;
    let cb = 0;
    let cc = 0;
    let cd = 1;
    let ce = 0;
    let cf = 0;

    const pushCtm = () => {
        if (sp < MAX_CTM_DEPTH) {
            const off = sp * 6;
            stack[off] = ca;
            stack[off + 1] = cb;
            stack[off + 2] = cc;
            stack[off + 3] = cd;
            stack[off + 4] = ce;
            stack[off + 5] = cf;
            sp++;
        } else {
            overflow++;
        }
    };
    const popCtm = () => {
        if (overflow > 0) {
            overflow--;
        } else if (sp > 0) {
            sp--;
            const off = sp * 6;
            ca = stack[off]!;
            cb = stack[off + 1]!;
            cc = stack[off + 2]!;
            cd = stack[off + 3]!;
            ce = stack[off + 4]!;
            cf = stack[off + 5]!;
        }
    };
    const mulCtm = (m: ArrayLike<number>) => {
        const m0 = m[0]!;
        const m1 = m[1]!;
        const m2 = m[2]!;
        const m3 = m[3]!;
        const m4 = m[4]!;
        const m5 = m[5]!;
        const na = ca * m0 + cc * m1;
        const nb = cb * m0 + cd * m1;
        const nc = ca * m2 + cc * m3;
        const nd = cb * m2 + cd * m3;
        const ne = ca * m4 + cc * m5 + ce;
        const nf = cb * m4 + cd * m5 + cf;
        ca = na;
        cb = nb;
        cc = nc;
        cd = nd;
        ce = ne;
        cf = nf;
    };

    const gridCols = Math.ceil(pageW / GRID_CELL_PT) + 1;
    const gridRows = Math.ceil(pageH / GRID_CELL_PT) + 1;
    const grid = new Map<number, GridCell>();
    const raw: RawBox[] = [];
    const rectOut: [number, number, number, number] = [0, 0, 0, 0];

    let pendingGroupBBox: ArrayLike<number> | null = null;
    let skipFormDepth = 0;
    let skipSp = 0;
    let skipOverflow = 0;
    let ska = 1;
    let skb = 0;
    let skc = 0;
    let skd = 1;
    let ske = 0;
    let skf = 0;
    let truncated = false;

    const walkLimit = Math.min(len, maxOps);
    for (let i = 0; i < walkLimit; i++) {
        if (
            hasClock &&
            (i & 1023) === 0 &&
            i > 0 &&
            performance.now() >= deadline
        ) {
            truncated = true;
            break;
        }
        const op = fnArray[i]!;
        if (skipFormDepth > 0) {
            if (op === OP_PAINT_FORM_BEGIN) {
                skipFormDepth++;
            } else if (op === OP_PAINT_FORM_END) {
                skipFormDepth--;
                if (skipFormDepth === 0) {
                    sp = skipSp;
                    overflow = skipOverflow;
                    ca = ska;
                    cb = skb;
                    cc = skc;
                    cd = skd;
                    ce = ske;
                    cf = skf;
                }
            }
            continue;
        }

        switch (op) {
            case OP_SAVE:
                pushCtm();
                break;
            case OP_RESTORE:
                popCtm();
                break;
            case OP_TRANSFORM: {
                const args = argsArray[i];
                if (isMat6(args)) mulCtm(args);
                break;
            }
            case OP_BEGIN_GROUP: {
                pushCtm();
                const args = argsArray[i] as ArrayLike<unknown> | undefined;
                const grp = args?.[0] as { bbox?: unknown } | undefined;
                pendingGroupBBox = isRect4(grp?.bbox) ? grp!.bbox : null;
                break;
            }
            case OP_END_GROUP:
                pendingGroupBBox = null;
                popCtm();
                break;
            case OP_PAINT_FORM_BEGIN: {
                const preSp = sp;
                const preOv = overflow;
                const preA = ca;
                const preB = cb;
                const preC = cc;
                const preD = cd;
                const preE = ce;
                const preF = cf;
                pushCtm();
                const args = argsArray[i] as ArrayLike<unknown> | undefined;
                if (isMat6(args?.[0])) mulCtm(args![0]);
                const bbox = isRect4(args?.[1]) ? args![1] : pendingGroupBBox;
                pendingGroupBBox = null;
                if (
                    bbox &&
                    projectRect(
                        bbox[0]!,
                        bbox[1]!,
                        bbox[2]!,
                        bbox[3]!,
                        ca,
                        cb,
                        cc,
                        cd,
                        ce,
                        cf,
                        viewport1,
                        pageW,
                        pageH,
                        rectOut,
                        false,
                    )
                ) {
                    const w = rectOut[2] - rectOut[0];
                    const h = rectOut[3] - rectOut[1];
                    const area = w * h;
                    if (
                        w >= MIN_FIG_W &&
                        h >= MIN_FIG_H &&
                        area < FORM_MAX_AREA_RATIO * pageArea
                    ) {
                        raw.push({
                            x0: rectOut[0],
                            y0: rectOut[1],
                            x1: rectOut[2],
                            y1: rectOut[3],
                            kind: "form",
                        });
                        skipFormDepth = 1;
                        skipSp = preSp;
                        skipOverflow = preOv;
                        ska = preA;
                        skb = preB;
                        skc = preC;
                        skd = preD;
                        ske = preE;
                        skf = preF;
                    }
                }
                break;
            }
            case OP_PAINT_FORM_END:
                popCtm();
                break;
            case OP_PAINT_IMAGE:
            case OP_PAINT_INLINE_IMAGE:
            case OP_PAINT_IMAGE_MASK: {
                if (
                    projectRect(
                        0,
                        0,
                        1,
                        1,
                        ca,
                        cb,
                        cc,
                        cd,
                        ce,
                        cf,
                        viewport1,
                        pageW,
                        pageH,
                        rectOut,
                        false,
                    )
                ) {
                    const w = rectOut[2] - rectOut[0];
                    const h = rectOut[3] - rectOut[1];
                    const area = w * h;
                    if (
                        w >= MIN_FIG_W &&
                        h >= MIN_FIG_H &&
                        area < RASTER_MAX_AREA_RATIO * pageArea
                    ) {
                        raw.push({
                            x0: rectOut[0],
                            y0: rectOut[1],
                            x1: rectOut[2],
                            y1: rectOut[3],
                            kind: "raster",
                        });
                    }
                }
                break;
            }
            case OP_PAINT_IMAGE_REPEAT: {
                const args = argsArray[i] as ArrayLike<unknown> | undefined;
                const sx = Number(args?.[1]);
                const sy = Number(args?.[2]);
                const positions = args?.[3] as ArrayLike<number> | undefined;
                if (
                    !Number.isFinite(sx) ||
                    !Number.isFinite(sy) ||
                    !positions ||
                    positions.length < 2
                ) {
                    break;
                }
                let ux0 = Infinity;
                let uy0 = Infinity;
                let ux1 = -Infinity;
                let uy1 = -Infinity;
                for (let k = 0; k + 1 < positions.length; k += 2) {
                    const px = positions[k]!;
                    const py = positions[k + 1]!;
                    if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
                    const qx = px + sx;
                    const qy = py + sy;
                    if (px < ux0) ux0 = px;
                    if (qx < ux0) ux0 = qx;
                    if (px > ux1) ux1 = px;
                    if (qx > ux1) ux1 = qx;
                    if (py < uy0) uy0 = py;
                    if (qy < uy0) uy0 = qy;
                    if (py > uy1) uy1 = py;
                    if (qy > uy1) uy1 = qy;
                }
                if (
                    ux1 > ux0 &&
                    uy1 > uy0 &&
                    projectRect(
                        ux0,
                        uy0,
                        ux1,
                        uy1,
                        ca,
                        cb,
                        cc,
                        cd,
                        ce,
                        cf,
                        viewport1,
                        pageW,
                        pageH,
                        rectOut,
                        false,
                    )
                ) {
                    const w = rectOut[2] - rectOut[0];
                    const h = rectOut[3] - rectOut[1];
                    const area = w * h;
                    if (
                        w >= MIN_FIG_W &&
                        h >= MIN_FIG_H &&
                        area < RASTER_MAX_AREA_RATIO * pageArea
                    ) {
                        raw.push({
                            x0: rectOut[0],
                            y0: rectOut[1],
                            x1: rectOut[2],
                            y1: rectOut[3],
                            kind: "raster",
                        });
                    }
                }
                break;
            }
            case OP_CONSTRUCT_PATH: {
                const args = argsArray[i] as ArrayLike<unknown> | undefined;
                const paintOp = args?.[0] as number;
                // 仅统计描边/填充绘制 op (20..27)，显式跳过 endPath(28) 与 clip(29/30)
                if (
                    typeof paintOp !== "number" ||
                    paintOp < OP_PAINT_STROKE ||
                    paintOp > OP_PAINT_CLOSE_EO_FILL_STROKE
                ) {
                    break;
                }
                const minMax = args?.[2];
                if (!isRect4(minMax)) break;
                if (
                    !projectRect(
                        minMax[0]!,
                        minMax[1]!,
                        minMax[2]!,
                        minMax[3]!,
                        ca,
                        cb,
                        cc,
                        cd,
                        ce,
                        cf,
                        viewport1,
                        pageW,
                        pageH,
                        rectOut,
                        true,
                    )
                ) {
                    break;
                }
                const x0 = rectOut[0];
                const y0 = rectOut[1];
                const x1 = rectOut[2];
                const y1 = rectOut[3];
                const w = x1 - x0;
                const h = y1 - y0;
                if (w > FRAME_W_RATIO * pageW && h > FRAME_H_RATIO * pageH) {
                    break;
                }
                const cx0 = clamp(
                    Math.floor(x0 / GRID_CELL_PT),
                    0,
                    gridCols - 1,
                );
                const cy0 = clamp(
                    Math.floor(y0 / GRID_CELL_PT),
                    0,
                    gridRows - 1,
                );
                const cx1 = clamp(
                    Math.floor(x1 / GRID_CELL_PT),
                    0,
                    gridCols - 1,
                );
                const cy1 = clamp(
                    Math.floor(y1 / GRID_CELL_PT),
                    0,
                    gridRows - 1,
                );
                for (let cy = cy0; cy <= cy1; cy++) {
                    const rowOff = cy * gridCols;
                    for (let cx = cx0; cx <= cx1; cx++) {
                        const key = rowOff + cx;
                        const inc = cy === cy0 && cx === cx0 ? 1 : 0;
                        const cell = grid.get(key);
                        if (!cell) {
                            grid.set(key, {
                                minX: x0,
                                minY: y0,
                                maxX: x1,
                                maxY: y1,
                                count: inc,
                            });
                        } else {
                            if (x0 < cell.minX) cell.minX = x0;
                            if (y0 < cell.minY) cell.minY = y0;
                            if (x1 > cell.maxX) cell.maxX = x1;
                            if (y1 > cell.maxY) cell.maxY = y1;
                            cell.count += inc;
                        }
                    }
                }
                break;
            }
            default:
                break;
        }
    }

    if (len > maxOps) truncated = true;

    // 预算超限时跳过矢量聚类，保留已收集的 raster / form 框
    if (!truncated && grid.size > 0) {
        const visited = new Set<number>();
        const queue: number[] = [];
        for (const startKey of grid.keys()) {
            if (visited.has(startKey)) continue;
            visited.add(startKey);
            queue.length = 0;
            queue.push(startKey);
            let minX = Infinity;
            let minY = Infinity;
            let maxX = -Infinity;
            let maxY = -Infinity;
            let opCount = 0;
            for (let q = 0; q < queue.length; q++) {
                const k = queue[q]!;
                const cell = grid.get(k)!;
                if (cell.minX < minX) minX = cell.minX;
                if (cell.minY < minY) minY = cell.minY;
                if (cell.maxX > maxX) maxX = cell.maxX;
                if (cell.maxY > maxY) maxY = cell.maxY;
                opCount += cell.count;
                const cx = k % gridCols;
                const cy = (k - cx) / gridCols;
                if (cx > 0) {
                    const n = k - 1;
                    if (grid.has(n) && !visited.has(n)) {
                        visited.add(n);
                        queue.push(n);
                    }
                }
                if (cx + 1 < gridCols) {
                    const n = k + 1;
                    if (grid.has(n) && !visited.has(n)) {
                        visited.add(n);
                        queue.push(n);
                    }
                }
                if (cy > 0) {
                    const n = k - gridCols;
                    if (grid.has(n) && !visited.has(n)) {
                        visited.add(n);
                        queue.push(n);
                    }
                }
                if (cy + 1 < gridRows) {
                    const n = k + gridCols;
                    if (grid.has(n) && !visited.has(n)) {
                        visited.add(n);
                        queue.push(n);
                    }
                }
            }
            const w = maxX - minX;
            const h = maxY - minY;
            const area = w * h;
            if (
                opCount >= VECTOR_MIN_OPS &&
                w >= MIN_FIG_W &&
                h >= MIN_FIG_H &&
                area >= VECTOR_MIN_AREA_RATIO * pageArea &&
                area <= VECTOR_MAX_AREA_RATIO * pageArea
            ) {
                raw.push({
                    x0: minX,
                    y0: minY,
                    x1: maxX,
                    y1: maxY,
                    kind: "vector",
                });
            }
        }
    }

    const merged = mergeNearBoxes(raw, MERGE_GAP_PT);
    const boxes: FigBox[] = merged
        .map((b) => ({
            x0: clamp(b.x0 / pageW, 0, 1),
            y0: clamp(b.y0 / pageH, 0, 1),
            x1: clamp(b.x1 / pageW, 0, 1),
            y1: clamp(b.y1 / pageH, 0, 1),
            kind: b.kind,
        }))
        .sort((a, b) => a.y0 - b.y0 || a.x0 - b.x0);
    return { boxes, truncated };
}

export function detectFiguresFromOpList(
    opList: OpListLike,
    viewport1: ViewportLike,
    opts?: DetectOpts,
): FigBox[] {
    return detectFiguresInternal(opList, viewport1, opts).boxes;
}

const pageCache = new WeakMap<object, FigBox[]>();
const truncatedPages = new WeakSet<object>();
const inflightFetch = new WeakMap<object, Promise<FigBox[]>>();

export function readCachedFigures(
    pdfPage: object | null | undefined,
): FigBox[] | null {
    if (!pdfPage) return null;
    return pageCache.get(pdfPage) ?? null;
}

/**
 * 检测指定 PDF 页面的插图框（结果按 pdfPage 对象 WeakMap 缓存）。
 * 默认仅读已完成的 operatorList 缓存（零 worker 调用）；仅 allowFetch === true 时允许回退 getOperatorList()。
 */
export async function detectPageFigures(
    pdfPage: PdfPageOpLike | null | undefined,
    opts?: DetectPageOpts,
): Promise<FigBox[]> {
    if (!pdfPage) return [];
    const hit = pageCache.get(pdfPage);
    if (hit && !(opts?.allowFetch && truncatedPages.has(pdfPage))) {
        return hit;
    }

    const cachedOp = readCachedOpList(pdfPage);
    if (cachedOp) {
        const res = detectFiguresInternal(
            cachedOp,
            pdfPage.getViewport({ scale: 1 }),
            { maxOps: opts?.maxOps, maxMs: opts?.maxMs },
        );
        pageCache.set(pdfPage, res.boxes);
        if (res.truncated) truncatedPages.add(pdfPage);
        else truncatedPages.delete(pdfPage);
        return res.boxes;
    }

    if (!opts?.allowFetch || typeof pdfPage.getOperatorList !== "function") {
        return [];
    }

    const existing = inflightFetch.get(pdfPage);
    if (existing) return existing;

    const p = pdfPage
        .getOperatorList({ annotationMode: ANNOTATION_MODE_ENABLE_FORMS })
        .then((opList) => {
            if (!opList) return [];
            const res = detectFiguresInternal(
                opList,
                pdfPage.getViewport({ scale: 1 }),
                { maxOps: opts?.maxOps, maxMs: opts?.maxMs },
            );
            pageCache.set(pdfPage, res.boxes);
            if (res.truncated) truncatedPages.add(pdfPage);
            else truncatedPages.delete(pdfPage);
            return res.boxes;
        })
        .catch(() => [] as FigBox[])
        .finally(() => {
            inflightFetch.delete(pdfPage);
        });
    inflightFetch.set(pdfPage, p);
    return p;
}
