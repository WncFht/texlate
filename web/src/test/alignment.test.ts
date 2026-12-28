import { describe, expect, it } from "vitest";
import {
    createPositionMapper,
    type Alignment,
} from "../reader/logic/alignment";

const heights = { original: [1, 1, 1, 1], translated: [1, 1, 1, 1, 1, 1] };

describe("createPositionMapper", () => {
    it("kind=pages 无 pairs → 同页码同 fraction，超界截断", () => {
        const map = createPositionMapper(
            { kind: "pages", heights },
            { original: 4, translated: 6 },
        );
        expect(map({ page: 2, fraction: 0.5 }, "original")).toEqual({
            page: 2,
            fraction: 0.5,
        });
        // 原文 4 页 → 译文 6 页方向不截断；反向 6→4 截断到 4
        expect(map({ page: 6, fraction: 0.9 }, "translated")).toEqual({
            page: 4,
            fraction: 0.9,
        });
    });

    it("landmarks：pairs 分段线性插值（页码偏移）", () => {
        const al: Alignment = {
            kind: "landmarks",
            heights,
            pairs: [
                {
                    id: "a",
                    original: { page: 1, fraction: 0 },
                    translated: { page: 1, fraction: 0 },
                },
                {
                    id: "b",
                    original: { page: 3, fraction: 0 },
                    translated: { page: 4, fraction: 0 },
                },
                {
                    id: "c",
                    original: { page: 4, fraction: 0 },
                    translated: { page: 6, fraction: 0 },
                },
            ],
        };
        const map = createPositionMapper(al, { original: 4, translated: 6 });
        // 原文 p3 顶 → 译文 p4 顶
        expect(map({ page: 3, fraction: 0 }, "original")).toMatchObject({
            page: 4,
            fraction: 0,
        });
        // 原文 p2 顶 = pairs a/b 中点 → 译文 p2.5 顶
        const mid = map({ page: 2, fraction: 0 }, "original");
        expect(mid.page).toBe(2);
        expect(mid.fraction).toBeCloseTo(0.5, 5);
        // 首对之前 clamp 到首对
        expect(map({ page: 1, fraction: 0 }, "original").page).toBe(1);
        // 末对之后 clamp
        expect(map({ page: 4, fraction: 0.9 }, "original")).toMatchObject({
            page: 6,
        });
    });

    it("landmarks 反向：译文 → 原文 同样走 pairs 分段插值", () => {
        const al: Alignment = {
            kind: "landmarks",
            heights,
            pairs: [
                {
                    id: "a",
                    original: { page: 1, fraction: 0 },
                    translated: { page: 1, fraction: 0 },
                },
                {
                    id: "b",
                    original: { page: 3, fraction: 0 },
                    translated: { page: 4, fraction: 0 },
                },
                {
                    id: "c",
                    original: { page: 4, fraction: 0 },
                    translated: { page: 6, fraction: 0 },
                },
            ],
        };
        const map = createPositionMapper(al, { original: 4, translated: 6 });
        // 译文 p4 顶（= pair b 锚点）→ 原文 p3 顶
        expect(map({ page: 4, fraction: 0 }, "translated")).toMatchObject({
            page: 3,
            fraction: 0,
        });
        // 译文 p2.5（a/b 段中点 x=1.5）→ 原文 p2 顶（y=1.0）
        const mid = map({ page: 2, fraction: 0.5 }, "translated");
        expect(mid.page).toBe(2);
        expect(mid.fraction).toBeCloseTo(0, 5);
        // 首对之前 clamp 到首对原文侧
        expect(map({ page: 1, fraction: 0 }, "translated")).toMatchObject({
            page: 1,
        });
        // 末对之后 clamp：译文 p6 → 原文 p4
        expect(map({ page: 6, fraction: 0.9 }, "translated")).toMatchObject({
            page: 4,
        });
    });

    it("regions 反向：译文 region 内位置映回原文 region 归一化坐标", () => {
        const al: Alignment = {
            kind: "landmarks",
            heights,
            pairs: [
                {
                    original: { page: 1, fraction: 0 },
                    translated: { page: 1, fraction: 0 },
                },
                {
                    original: { page: 4, fraction: 0 },
                    translated: { page: 6, fraction: 0 },
                },
            ],
            regions: [
                {
                    id: "figure.1",
                    original: { page: 2, start: 0.2, end: 0.6 },
                    translated: { page: 3, start: 0.4, end: 0.8 },
                },
            ],
        };
        const map = createPositionMapper(al, { original: 4, translated: 6 });
        // 译文 region 中点 (p3,f0.6) → 原文 region 中点 (p2,f0.4)
        const out = map({ page: 3, fraction: 0.6 }, "translated");
        expect(out.page).toBe(2);
        expect(out.fraction).toBeCloseTo(0.4, 5);
        // region 端点：译文 p3 f0.8（区间尾）→ 原文 p2 f0.6
        const tail = map({ page: 3, fraction: 0.8 }, "translated");
        expect(tail.page).toBe(2);
        expect(tail.fraction).toBeCloseTo(0.6, 5);
    });

    it("regions 优先于 pairs：图浮动块内按归一化位置映射", () => {
        const al: Alignment = {
            kind: "landmarks",
            heights,
            pairs: [
                {
                    original: { page: 1, fraction: 0 },
                    translated: { page: 1, fraction: 0 },
                },
                {
                    original: { page: 4, fraction: 0 },
                    translated: { page: 6, fraction: 0 },
                },
            ],
            regions: [
                {
                    id: "figure.1",
                    original: { page: 2, start: 0.2, end: 0.6 },
                    translated: { page: 3, start: 0.4, end: 0.8 },
                },
            ],
        };
        const map = createPositionMapper(al, { original: 4, translated: 6 });
        // 原文 region 中点 (p2,f0.4) → 译文 region 中点 (p3,f0.6)
        const out = map({ page: 2, fraction: 0.4 }, "original");
        expect(out.page).toBe(3);
        expect(out.fraction).toBeCloseTo(0.6, 5);
    });

    it("viewport 字段透传", () => {
        const map = createPositionMapper(
            { kind: "pages", heights },
            { original: 4, translated: 6 },
        );
        expect(
            map({ page: 1, fraction: 0.1, viewport: 0.2 }, "original").viewport,
        ).toBe(0.2);
    });

    it("heights 缺失时按每页 1 计", () => {
        const map = createPositionMapper(
            {
                kind: "landmarks",
                pairs: [
                    {
                        original: { page: 1, fraction: 0 },
                        translated: { page: 1, fraction: 0 },
                    },
                    {
                        original: { page: 4, fraction: 0 },
                        translated: { page: 6, fraction: 0 },
                    },
                ],
            },
            { original: 4, translated: 6 },
        );
        const out = map({ page: 2, fraction: 0.5 }, "original"); // x=1.5 → y=2.5 → p3 f0.5
        expect(out.page).toBe(3);
        expect(out.fraction).toBeCloseTo(0.5, 5);
    });

    it("colAware：pairs 带 x → 阅读序线性化（右栏顶排在左栏底之后）", () => {
        const al: Alignment = {
            kind: "landmarks",
            heights,
            pairs: [
                {
                    id: "a",
                    original: { page: 1, fraction: 0, x: 0.1 },
                    translated: { page: 1, fraction: 0, x: 0.1 },
                },
                {
                    id: "b",
                    original: { page: 2, fraction: 0.9, x: 0.1 },
                    translated: { page: 2, fraction: 0.9, x: 0.1 },
                },
                {
                    id: "c",
                    original: { page: 2, fraction: 0.1, x: 0.6 },
                    translated: { page: 2, fraction: 0.1, x: 0.6 },
                },
                {
                    id: "d",
                    original: { page: 3, fraction: 0, x: 0.1 },
                    translated: { page: 3, fraction: 0, x: 0.1 },
                },
            ],
        };
        const map = createPositionMapper(al, { original: 4, translated: 6 });
        // 右栏顶 (p2,.05,x.6)：阅读序位 1.525（左栏底 1.45 之后）——
        // 映回右栏顶；旧版 page+frac 线性位 1.05 会错落到 a/b 段
        const rt = map({ page: 2, fraction: 0.05, x: 0.6 }, "original");
        expect(rt.page).toBe(2);
        expect(rt.fraction).toBeCloseTo(0.05, 2);
        // 左栏底 (p2,.9,x.1) 映回左栏底，不穿栏
        const lb = map({ page: 2, fraction: 0.9, x: 0.1 }, "original");
        expect(lb.page).toBe(2);
        expect(lb.fraction).toBeCloseTo(0.9, 2);
    });

    it("dropOutliers：离群锚被剔——插值不被拽出 V 形", () => {
        const al: Alignment = {
            kind: "landmarks",
            heights,
            pairs: [
                {
                    id: "a",
                    original: { page: 1, fraction: 0 },
                    translated: { page: 1, fraction: 0 },
                },
                {
                    id: "b",
                    original: { page: 2, fraction: 0 },
                    translated: { page: 2, fraction: 0 },
                },
                // 假锚：原文 p3 错锚到译文 p6（邻锚期望 ~p3，偏 3 页 > 2 均页高）
                {
                    id: "bad",
                    original: { page: 3, fraction: 0 },
                    translated: { page: 6, fraction: 0 },
                },
                {
                    id: "c",
                    original: { page: 4, fraction: 0 },
                    translated: { page: 4, fraction: 0 },
                },
                {
                    id: "d",
                    original: { page: 5, fraction: 0 },
                    translated: { page: 5, fraction: 0 },
                },
            ],
        };
        const map = createPositionMapper(al, { original: 4, translated: 6 });
        // 原文 p3 顶剔除假锚后在 b/c 间插 → 译文 p3；不剔则落 p6
        expect(map({ page: 3, fraction: 0 }, "original")).toMatchObject({
            page: 3,
            fraction: 0,
        });
        // 反向同样剔：译文 p6 映回原文末段（d 锚 p5 后 clamp 域），不落到 p3 假锚
        const back = map({ page: 6, fraction: 0 }, "translated");
        expect(back.page).toBeGreaterThanOrEqual(4);
    });

    it("双栏去交错：1D 纵轨按左栏平滑前进，避免左底↔右顶反转造出大平台", () => {
        const al: Alignment = {
            kind: "landmarks",
            heights: { original: [1, 1, 1], translated: [1, 1, 1, 1] },
            pairs: [
                // p1 单栏标题（col=0）
                {
                    id: "title",
                    original: { page: 1, fraction: 0.05, x: 0.15 },
                    translated: { page: 1, fraction: 0.05, x: 0.15 },
                },
                // p2 左栏 → 译文 p2，右栏因浮动图错页到译文 p3
                {
                    id: "p2-l1",
                    original: { page: 2, fraction: 0.1, x: 0.15 },
                    translated: { page: 2, fraction: 0.1, x: 0.15 },
                },
                {
                    id: "p2-l2",
                    original: { page: 2, fraction: 0.5, x: 0.15 },
                    translated: { page: 2, fraction: 0.5, x: 0.15 },
                },
                {
                    id: "p2-l3",
                    original: { page: 2, fraction: 0.9, x: 0.15 },
                    translated: { page: 2, fraction: 0.9, x: 0.15 },
                },
                {
                    id: "p2-r1",
                    original: { page: 2, fraction: 0.1, x: 0.65 },
                    translated: { page: 3, fraction: 0.1, x: 0.15 },
                },
                {
                    id: "p2-r2",
                    original: { page: 2, fraction: 0.9, x: 0.65 },
                    translated: { page: 3, fraction: 0.9, x: 0.15 },
                },
                // p3 仅有右栏锚点 → 回退保留右栏
                {
                    id: "p3-r1",
                    original: { page: 3, fraction: 0.5, x: 0.65 },
                    translated: { page: 4, fraction: 0.5, x: 0.65 },
                },
            ],
        };
        const map = createPositionMapper(al, { original: 3, translated: 4 });

        // p2 垂直滚动紧跟左栏（译文 p2 0.1→0.5→0.9），不会被右栏 p3 拉出平台
        const top = map({ page: 2, fraction: 0.1 }, "original");
        const mid = map({ page: 2, fraction: 0.5 }, "original");
        const bot = map({ page: 2, fraction: 0.9 }, "original");
        expect(top.page).toBe(2);
        expect(top.fraction).toBeCloseTo(0.1, 4);
        expect(mid.page).toBe(2);
        expect(mid.fraction).toBeCloseTo(0.5, 4);
        expect(bot.page).toBe(2);
        expect(bot.fraction).toBeCloseTo(0.9, 4);

        // 仅右栏的 p3 保留兜底锚点
        const p3 = map({ page: 3, fraction: 0.5 }, "original");
        expect(p3.page).toBe(4);
        expect(p3.fraction).toBeCloseTo(0.5, 4);

        // 2D 定点查询仍精准区分左右栏
        expect(map({ page: 2, fraction: 0.1, x: 0.15 }, "original").page).toBe(
            2,
        );
        expect(map({ page: 2, fraction: 0.1, x: 0.65 }, "original").page).toBe(
            3,
        );
    });

    it("2D 离群剔除：右栏大偏移锚不被 1D 交错序误杀，真离群仍被剔除", () => {
        const al: Alignment = {
            kind: "landmarks",
            heights: {
                original: [1, 1, 1, 1, 1, 1],
                translated: [1, 1, 1, 1, 1, 1, 1, 1, 1],
            },
            pairs: [
                {
                    id: "p1",
                    original: { page: 1, fraction: 0.1, x: 0.15 },
                    translated: { page: 1, fraction: 0.1, x: 0.15 },
                },
                {
                    id: "p2-l1",
                    original: { page: 2, fraction: 0.1, x: 0.15 },
                    translated: { page: 2, fraction: 0.1, x: 0.15 },
                },
                {
                    id: "p2-l2",
                    original: { page: 2, fraction: 0.9, x: 0.15 },
                    translated: { page: 2, fraction: 0.9, x: 0.15 },
                },
                // 合法右栏：因大浮动图错页到译文 p4.5（1D 序夹在 p2-l1/p2-l2 间偏 >2 页）
                {
                    id: "p2-r1",
                    original: { page: 2, fraction: 0.12, x: 0.65 },
                    translated: { page: 4, fraction: 0.5, x: 0.15 },
                },
                {
                    id: "p2-r2",
                    original: { page: 2, fraction: 0.9, x: 0.65 },
                    translated: { page: 5, fraction: 0.3, x: 0.15 },
                },
                {
                    id: "p3",
                    original: { page: 3, fraction: 0.1, x: 0.15 },
                    translated: { page: 5, fraction: 0.6, x: 0.15 },
                },
                // 真离群：左右邻锚均匀隔开 1 页，错跳到译文 p9（偏 ~3 页 > 2 均页高）
                {
                    id: "bad",
                    original: { page: 4, fraction: 0.1, x: 0.15 },
                    translated: { page: 9, fraction: 0.5, x: 0.15 },
                },
                {
                    id: "p5",
                    original: { page: 5, fraction: 0.1, x: 0.15 },
                    translated: { page: 6, fraction: 0.5, x: 0.15 },
                },
                {
                    id: "p6",
                    original: { page: 6, fraction: 0.1, x: 0.15 },
                    translated: { page: 7, fraction: 0.5, x: 0.15 },
                },
            ],
        };
        const map = createPositionMapper(al, { original: 6, translated: 9 });
        // 合法右栏未被误杀：定点查询精确落译文 p4 f0.5
        const rightTop = map({ page: 2, fraction: 0.12, x: 0.65 }, "original");
        expect(rightTop.page).toBe(4);
        expect(rightTop.fraction).toBeCloseTo(0.5, 4);
        // 真离群被剔：p4 落回 p3/p5 中点（2D: (4.30+5.25)/2=4.775 → p5；1D: (4.6+5.5)/2=5.05 → p6）而非 p9
        const badPos = map({ page: 4, fraction: 0.1, x: 0.15 }, "original");
        expect(badPos.page).toBe(5);
        expect(badPos.fraction).toBeCloseTo(0.55, 4);
        const bad1d = map({ page: 4, fraction: 0.1 }, "original");
        expect(bad1d.page).toBe(6);
        expect(bad1d.fraction).toBeCloseTo(0.05, 4);
    });

    it("空 pairs 与稀疏单栏页（无 x）退化平滑且严格单调", () => {
        const empty = createPositionMapper(
            { kind: "landmarks", heights, pairs: [] },
            { original: 4, translated: 6 },
        );
        expect(empty({ page: 2, fraction: 0.5 }, "original")).toEqual({
            page: 2,
            fraction: 0.5,
        });
        const sparse = createPositionMapper(
            {
                kind: "landmarks",
                heights,
                pairs: [
                    {
                        id: "only",
                        original: { page: 2, fraction: 0.5 },
                        translated: { page: 3, fraction: 0.2 },
                    },
                ],
            },
            { original: 4, translated: 6 },
        );
        let prev = -1;
        for (let p = 1; p <= 4; p++) {
            for (const f of [0, 0.25, 0.5, 0.75, 1]) {
                const out = sparse({ page: p, fraction: f }, "original");
                const lin = out.page - 1 + out.fraction;
                expect(lin).toBeGreaterThanOrEqual(prev - 1e-9);
                prev = lin;
            }
        }
    });
});
