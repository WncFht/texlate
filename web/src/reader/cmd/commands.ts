// commands —— 命令注册表内核（when 谓词编译器 + Registry）+ 阅读器内置命令表。
// 合并原 cmd/cmdreg.ts + cmd/commands.ts，彻底删除 MENU_LABELS 临时垫片
// （所有 menu.* 键已 100% 落地 i18n/zh.ts 与 en.ts）。

import { flattenCtx, type HitCtx, type PaneSide } from "./hitContext";
import { t, tPath } from "../../i18n";

// ================================================================ when 求值

export type Ctx = Record<string, unknown>;

type Tok =
    | { t: "key"; v: string }
    | { t: "lit"; v: string | boolean }
    | { t: "op"; v: "!" | "&&" | "||" | "==" | "!=" }
    | { t: "lp" }
    | { t: "rp" };

type Ast =
    | { k: "key"; v: string }
    | { k: "not"; a: Ast }
    | { k: "and" | "or"; a: Ast; b: Ast }
    | { k: "eq" | "ne"; a: Ast; b: string | boolean };

const TOKEN_RE =
    /\s*(?:(==|!=|&&|\|\||!)|([()])|('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|true|false)|([A-Za-z_][A-Za-z0-9_.-]*))/y;

function lex(src: string): Tok[] {
    const toks: Tok[] = [];
    let i = 0;
    while (i < src.length) {
        TOKEN_RE.lastIndex = i;
        const m = TOKEN_RE.exec(src);
        if (!m || m.index !== i)
            throw new Error(
                `when: bad token at ${i} in ${JSON.stringify(src)}`,
            );
        i = TOKEN_RE.lastIndex;
        if (m[1])
            toks.push({
                t: "op",
                v: m[1] as "!" | "&&" | "||" | "==" | "!=",
            });
        else if (m[2] === "(") toks.push({ t: "lp" });
        else if (m[2] === ")") toks.push({ t: "rp" });
        else if (m[3] !== undefined) {
            const s = m[3];
            toks.push({
                t: "lit",
                v:
                    s === "true"
                        ? true
                        : s === "false"
                          ? false
                          : s.slice(1, -1).replace(/\\(.)/g, "$1"),
            });
        } else toks.push({ t: "key", v: m[4]! });
    }
    return toks;
}

function parse(src: string): Ast {
    const toks = lex(src);
    let p = 0;
    const peek = () => toks[p];
    const eat = () => toks[p++];
    const orExpr = (): Ast => {
        let a = andExpr();
        while (peek()?.t === "op" && (peek() as { v: string }).v === "||") {
            eat();
            a = { k: "or", a, b: andExpr() };
        }
        return a;
    };
    const andExpr = (): Ast => {
        let a = unary();
        while (peek()?.t === "op" && (peek() as { v: string }).v === "&&") {
            eat();
            a = { k: "and", a, b: unary() };
        }
        return a;
    };
    const unary = (): Ast => {
        const t = peek();
        if (t?.t === "op" && t.v === "!") {
            eat();
            return { k: "not", a: unary() };
        }
        return cmp();
    };
    const cmp = (): Ast => {
        const a = primary();
        const t = peek();
        if (t?.t === "op" && (t.v === "==" || t.v === "!=")) {
            eat();
            const l = eat();
            if (l?.t !== "lit")
                throw new Error(
                    `when: ${t.v} needs literal, got ${JSON.stringify(l)}`,
                );
            return { k: t.v === "==" ? "eq" : "ne", a, b: l.v };
        }
        return a;
    };
    const primary = (): Ast => {
        const t = eat();
        if (!t) throw new Error("when: unexpected end");
        if (t.t === "key") return { k: "key", v: t.v };
        if (t.t === "lp") {
            const a = orExpr();
            const r = eat();
            if (r?.t !== "rp") throw new Error("when: missing )");
            return a;
        }
        throw new Error(`when: unexpected ${JSON.stringify(t)}`);
    };
    const ast = orExpr();
    if (p !== toks.length)
        throw new Error(`when: trailing tokens in ${JSON.stringify(src)}`);
    return ast;
}

function ev(a: Ast, ctx: Ctx): boolean {
    switch (a.k) {
        case "key":
            return !!ctx[a.v];
        case "not":
            return !ev(a.a, ctx);
        case "and":
            return ev(a.a, ctx) && ev(a.b, ctx);
        case "or":
            return ev(a.a, ctx) || ev(a.b, ctx);
        case "eq":
            return eqVal(a.a, ctx) === a.b;
        case "ne":
            return eqVal(a.a, ctx) !== a.b;
    }
}
const eqVal = (a: Ast, ctx: Ctx) =>
    a.k === "key" ? (ctx[a.v] as string | boolean) : ev(a, ctx);

const whenCache = new Map<string, (ctx: Ctx) => boolean>();
export const whenCacheSize = () => whenCache.size;

export function compileWhen(src: string): (ctx: Ctx) => boolean {
    let f = whenCache.get(src);
    if (!f) {
        const ast = parse(src);
        f = (ctx) => ev(ast, ctx);
        whenCache.set(src, f);
    }
    return f;
}

export function evalWhen(src: string, ctx: Ctx): boolean {
    return compileWhen(src)(ctx);
}

export function whenKeys(src: string): string[] {
    const out: string[] = [];
    const walk = (a: Ast) => {
        if (a.k === "key") out.push(a.v);
        else if (a.k === "not") walk(a.a);
        else if (a.k === "and" || a.k === "or") {
            walk(a.a);
            walk(a.b);
        } else walk(a.a);
    };
    walk(parse(src));
    return out;
}

export interface Command<C extends Ctx = Ctx> {
    id: string;
    title: string;
    when?: string;
    enableWhen?: string;
    keys?: string[];
    sec?: string;
    bar?: boolean;
    run(ctx: C): void | Promise<void>;
}

export class Registry<C extends Ctx = Ctx> {
    private cmds: Command<C>[] = [];
    private byId = new Map<string, Command<C>>();

    register(cmd: Command<C>): this {
        if (this.byId.has(cmd.id))
            throw new Error(`cmdreg: duplicate id ${cmd.id}`);
        if (cmd.when !== undefined) compileWhen(cmd.when);
        if (cmd.enableWhen !== undefined) compileWhen(cmd.enableWhen);
        this.cmds.push(cmd);
        this.byId.set(cmd.id, cmd);
        return this;
    }
    registerAll(cmds: Command<C>[]): this {
        for (const c of cmds) this.register(c);
        return this;
    }
    upsert(cmd: Command<C>): this {
        if (this.byId.has(cmd.id)) this.unregister(cmd.id);
        return this.register(cmd);
    }
    unregister(id: string): boolean {
        const c = this.byId.get(id);
        if (!c) return false;
        this.byId.delete(id);
        this.cmds = this.cmds.filter((x) => x !== c);
        return true;
    }

    visible(ctx: C): Command<C>[] {
        return this.cmds.filter(
            (c) => c.when === undefined || compileWhen(c.when)(ctx),
        );
    }
    enabled(ctx: C): Command<C>[] {
        return this.visible(ctx).filter((c) => this.isEnabled(c, ctx));
    }
    isEnabled(cmd: Command<C>, ctx: C): boolean {
        return cmd.enableWhen === undefined || compileWhen(cmd.enableWhen)(ctx);
    }
    eval(ctx: C): Command<C>[] {
        return this.visible(ctx);
    }
    get(id: string): Command<C> | undefined {
        return this.byId.get(id);
    }

    byKey(chord: string, ctx: C): Command<C> | undefined {
        for (const c of this.cmds) {
            if (!c.keys?.includes(chord)) continue;
            if (c.when !== undefined && !compileWhen(c.when)(ctx)) continue;
            if (!this.isEnabled(c, ctx)) continue;
            return c;
        }
        return undefined;
    }

    async run(id: string, ctx: C): Promise<boolean> {
        const c = this.byId.get(id);
        if (!c) return false;
        if (c.when !== undefined && !compileWhen(c.when)(ctx)) return false;
        if (!this.isEnabled(c, ctx)) return false;
        await c.run(ctx);
        return true;
    }
    async runUnchecked(id: string, ctx: C): Promise<boolean> {
        const c = this.byId.get(id);
        if (!c) return false;
        await c.run(ctx);
        return true;
    }

    get size(): number {
        return this.cmds.length;
    }
    all(): readonly Command<C>[] {
        return this.cmds;
    }
}

export function auditWhenKeys(
    cmds: readonly Command[],
    ctxKeys: readonly string[],
): { id: string; clause: string; keys: string[] }[] {
    const produced = new Set(ctxKeys);
    const bad: { id: string; clause: string; keys: string[] }[] = [];
    for (const c of cmds) {
        for (const clause of ["when", "enableWhen"] as const) {
            const src = c[clause];
            if (src === undefined) continue;
            const missing = [...new Set(whenKeys(src))].filter(
                (k) => !produced.has(k),
            );
            if (missing.length) bad.push({ id: c.id, clause, keys: missing });
        }
    }
    return bad;
}

// ================================================================ 内置命令表

export interface CmdCtx extends Ctx {
    hit: HitCtx;
    deps: CmdDeps;
}

export function makeCmdCtx(hit: HitCtx, deps: CmdDeps): CmdCtx {
    return { ...flattenCtx(hit), hit, deps };
}

export interface CmdDeps {
    writeText?(text: string): void | Promise<void>;
    openFind?(query?: string): void;
    citeCard?(cite: HitCtx["cite"]): void;
    citeJump?(cite: HitCtx["cite"]): void;
    retranslate?(seq: number): void;
    chunkText?(key: string, lang: PaneSide): string | null;
    toastOk?(msg: string): void;
    toastErr?(msg: string): void;
}

/** 命令显示名：title 经 i18n t-path 解析，未命中时回退 id。 */
export function cmdLabel(c: { id: string; title: string }): string {
    return tPath(c.title) ?? c.id;
}

const writeText = async (deps: CmdDeps, text: string): Promise<void> => {
    try {
        if (deps.writeText) {
            await deps.writeText(text);
        } else if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(text);
        } else {
            throw new Error("clipboard unavailable");
        }
        deps.toastOk?.(t.reader.copied);
    } catch {
        deps.toastErr?.(t.reader.copyLatex.failed);
    }
};

export const cleanChunkElText = (el: Element): string | null => {
    const clone = el.cloneNode(true) as Element;
    for (const noise of clone.querySelectorAll(
        ".chunk-badge, .chunk-retx, .katex-mathml, annotation, script, style",
    )) {
        noise.remove();
    }
    return clone.textContent?.trim() || null;
};

const pairTextOf = (ctx: CmdCtx, key: string): string | null => {
    const en = ctx.deps.chunkText?.(key, "en") ?? null;
    const zh = ctx.deps.chunkText?.(key, "zh") ?? null;
    if (en == null && zh == null) return null;
    return [en, zh].filter((s) => s != null && s !== "").join("\n\n");
};

export function registerCommands(
    reg: Registry<CmdCtx>,
    _deps: CmdDeps = {},
): Registry<CmdCtx> {
    const cmds: Command<CmdCtx>[] = [
        {
            id: "sel.copy",
            title: "menu.sel.copy",
            sec: "sel",
            bar: true,
            keys: ["C"],
            when: "sel.text",
            run: (c) => writeText(c.deps, c.hit.sel.text),
        },
        {
            id: "sel.copyPair",
            title: "menu.sel.copyPair",
            sec: "sel",
            bar: true,
            when: "sel.text && sel.inChunk && chunk.counterpartAvail",
            run: (c) => {
                const parts = c.hit.sel.chunks
                    .map((k) => pairTextOf(c, k))
                    .filter((s): s is string => s != null && s !== "");
                writeText(
                    c.deps,
                    parts.length ? parts.join("\n\n") : c.hit.sel.text,
                );
            },
        },
        {
            id: "sel.find",
            title: "menu.sel.find",
            sec: "sel",
            bar: true,
            keys: ["L"],
            when: "sel.text && caps.findInPane",
            run: (c) => c.deps.openFind?.(c.hit.sel.trimmed),
        },
        {
            id: "cite.card",
            title: "menu.cite.card",
            sec: "cite",
            when: "cite.targetKind == 'bib' && (cite.entryText || cite.cardFillable)",
            run: (c) => c.deps.citeCard?.(c.hit.cite),
        },
        {
            id: "cite.jump",
            title: "menu.cite.jump",
            sec: "cite",
            when: "cite.targetExists",
            run: (c) => c.deps.citeJump?.(c.hit.cite),
        },
        {
            id: "chunk.retx",
            title: "menu.chunk.retx",
            sec: "chunk",
            bar: true,
            when: "caps.retx && chunk.intSeq && sel.singleChunk",
            enableWhen: "!chunk.pending",
            run: (c) => {
                if (c.hit.chunk.intSeq != null)
                    c.deps.retranslate?.(c.hit.chunk.intSeq);
            },
        },
    ];
    for (const cmd of cmds) reg.upsert(cmd);
    return reg;
}
