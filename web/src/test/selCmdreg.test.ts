// selCmdreg —— Registry 类型安全谓词语义 + commands 表审计。
// 覆盖：duplicate id、unregister 幂等、visible/enabled/eval、run/runUnchecked、
// byKey 注册序分发、内置 6 条命令 id/i18n/sec、chunk.retx pending 与多段语义。

import { describe, expect, it } from "vitest";
import {
    makeCmdCtx,
    registerCommands,
    Registry,
    type CmdCtx,
    type Command,
} from "../reader/cmd/commands";
import { tPath } from "../i18n";
import type { HitCtx } from "../reader/cmd/hitContext";

// ============================================================ Registry 语义

type TestCtx = {
    a?: boolean | number;
    b?: boolean;
    en?: boolean | number;
    x?: boolean;
};

const mk = (
    id: string,
    over: Partial<Command<TestCtx>> = {},
): Command<TestCtx> => ({
    id,
    title: `menu.${id}`,
    run: () => {},
    ...over,
});

describe("Registry", () => {
    it("duplicate id rejected at register time", () => {
        const r = new Registry<TestCtx>().register(mk("a"));
        expect(() => r.register(mk("a"))).toThrow(/duplicate/);
    });
    it("unregister removes + is idempotent-false on second call", () => {
        const r = new Registry<TestCtx>().register(mk("a"));
        expect(r.unregister("a")).toBe(true);
        expect(r.unregister("a")).toBe(false);
        expect(r.size).toBe(0);
    });
    it("visible = when pass; enabled = when + enableWhen", () => {
        const r = new Registry<TestCtx>()
            .register(mk("v1", { when: (c) => !!c.a }))
            .register(mk("v2", { when: (c) => !!c.b }))
            .register(
                mk("v3", {
                    when: (c) => !!c.a,
                    enableWhen: (c) => !!c.en,
                }),
            );
        const ctx: TestCtx = { a: 1 };
        expect(r.visible(ctx).map((c) => c.id)).toEqual(["v1", "v3"]);
        expect(r.enabled(ctx).map((c) => c.id)).toEqual(["v1"]);
        // enableWhen 满足后启用——visible 集不变（disabled 不 hidden）
        expect(r.enabled({ a: 1, en: 1 }).map((c) => c.id)).toEqual([
            "v1",
            "v3",
        ]);
        // eval() = 可见集别名
        expect(r.eval(ctx).map((c) => c.id)).toEqual(["v1", "v3"]);
    });
    it("run() refuses invisible/disabled; runUnchecked bypasses gates", async () => {
        const log: string[] = [];
        const r = new Registry<TestCtx>()
            .register({
                ...mk("a", { when: (c) => !!c.x }),
                run: () => void log.push("a"),
            })
            .register({
                ...mk("b", { enableWhen: (c) => !!c.en }),
                run: () => void log.push("b"),
            });
        expect(await r.run("a", {})).toBe(false);
        expect(await r.run("b", {})).toBe(false); // enableWhen 未满足
        expect(log).toEqual([]);
        expect(await r.run("b", { en: 1 })).toBe(true);
        expect(await r.runUnchecked("a", {})).toBe(true);
        expect(await r.run("missing", {})).toBe(false);
        expect(log).toEqual(["b", "a"]);
    });
    it("byKey dispatches first when+enabled match in register order", async () => {
        const log: string[] = [];
        const r = new Registry<TestCtx>()
            .register({
                ...mk("a", { keys: ["s"], when: (c) => !!c.x }),
                run: () => void log.push("a"),
            })
            .register({
                ...mk("b", { keys: ["s"] }),
                run: () => void log.push("b"),
            });
        const hit = r.byKey("s", {});
        expect(hit?.id).toBe("b"); // a 的 when 不过 → 落到 b
        const hit2 = r.byKey("s", { x: true });
        expect(hit2?.id).toBe("a"); // 注册序优先
        expect(r.byKey("q", {})).toBeUndefined();
    });
});

// ============================================================ commands 表审计

describe("registerCommands (floatbar + cite focus)", () => {
    const reg = () => registerCommands(new Registry<CmdCtx>());

    it("registers only active commands, excluding dead context-menu commands", () => {
        const ids = reg()
            .all()
            .map((c) => c.id);
        expect(ids.sort()).toEqual(
            [
                "sel.copy",
                "sel.copyPair",
                "sel.find",
                "cite.card",
                "cite.jump",
                "chunk.retx",
            ].sort(),
        );
        for (const excluded of [
            "sel.explain",
            "sel.xlat",
            "math.copyTex",
            "math.copyMathml",
            "chunk.copyTex",
            "chunk.copySrc",
            "chunk.copyZh",
            "chunk.copyPair",
            "chunk.copyLink",
            "cite.usages",
            "cite.translate",
            "cite.refsAll",
            "cite.copy",
            "cite.arxiv",
            "cite.doi",
            "cite.alphaxiv",
            "pane.find",
            "pane.navBack",
            "pane.navFwd",
        ])
            expect(reg().get(excluded)).toBeUndefined();
    });
    it("is idempotent — second call replaces, no dup-throw", () => {
        const r = reg();
        registerCommands(r);
        registerCommands(r);
        expect(r.size).toBe(6);
    });
    it("every id has i18n zh+en label and a known sec", () => {
        const secs = new Set<string>(["sel", "cite", "chunk"]);
        for (const c of reg().all()) {
            expect(tPath(c.title), c.id).toBeTruthy();
            expect(secs.has(c.sec!), `${c.id}.sec`).toBe(true);
            expect(c.title).toBe(`menu.${c.id}`);
        }
    });
    it("chunk.retx: pending → visible-but-disabled; multi-chunk → hidden; seq=0 allowed", () => {
        const hit: HitCtx = {
            sel: {
                text: "selected",
                trimmed: "selected",
                arxivId: null,
                inChunk: true,
                singleChunk: true,
                chunks: ["S1.p4"],
                range: null,
            },
            cite: {
                targetKind: null,
                targetExists: false,
                bibkey: null,
                entryText: null,
                cardFillable: false,
                arxivId: null,
                doi: null,
                targetId: null,
                targetEl: null,
                anchorEl: null,
            },
            math: { tex: null, mathml: null, el: null },
            sent: { sid: null, bead: null },
            chunk: {
                key: "S1.p4",
                intSeq: 7,
                kind: "section",
                el: null,
                counterpartAvail: false,
                pending: true,
            },
            view: "dom",
            paneSide: "en",
            caps: {
                findInPane: false,
                assist: false,
                retx: true,
                discover: false,
                navBack: false,
                navFwd: false,
                linkScheme: false,
            },
            target: null,
        };
        const ctx = makeCmdCtx(hit, {});
        const r = reg();
        const ids = (list: Command<CmdCtx>[]) => list.map((c) => c.id);
        expect(ids(r.visible(ctx))).toContain("chunk.retx"); // pending 仍可见
        expect(ids(r.enabled(ctx))).not.toContain("chunk.retx"); // 但禁用
        // seq=0 仍判定为合法可重译 chunk
        const seq0Ctx = makeCmdCtx(
            {
                ...hit,
                chunk: { ...hit.chunk, intSeq: 0, pending: false },
            },
            {},
        );
        expect(ids(r.enabled(seq0Ctx))).toContain("chunk.retx");
        // 跨多段选区隐藏 chunk.retx
        const multiCtx = makeCmdCtx(
            {
                ...hit,
                sel: {
                    ...hit.sel,
                    singleChunk: false,
                    chunks: ["S1.p4", "S1.p5"],
                },
            },
            {},
        );
        expect(ids(r.visible(multiCtx))).not.toContain("chunk.retx");
        expect(r.get("sel.copy")?.keys).toEqual(["C"]);
        expect(r.get("sel.find")?.keys).toEqual(["L"]);
        expect(r.get("chunk.retx")?.bar).toBe(true);
    });
});
