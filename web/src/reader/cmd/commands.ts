// commands —— 命令注册表内核（类型安全谓词 Registry）+ 阅读器内置命令表。
// 合并原 cmd/cmdreg.ts + cmd/commands.ts，彻底删除 MENU_LABELS 临时垫片与字符串 DSL 解析器。

import type { HitCtx, PaneSide } from "./hitContext";
import { t, tPath } from "../../i18n";

export interface Command<C = CmdCtx> {
    id: string;
    title: string;
    when?: (ctx: C) => boolean;
    enableWhen?: (ctx: C) => boolean;
    keys?: string[];
    sec?: string;
    bar?: boolean;
    run(ctx: C): void | Promise<void>;
}

export class Registry<C = CmdCtx> {
    private cmds: Command<C>[] = [];
    private byId = new Map<string, Command<C>>();

    register(cmd: Command<C>): this {
        if (this.byId.has(cmd.id))
            throw new Error(`cmdreg: duplicate id ${cmd.id}`);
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
        return this.cmds.filter((c) => !c.when || c.when(ctx));
    }
    enabled(ctx: C): Command<C>[] {
        return this.visible(ctx).filter((c) => this.isEnabled(c, ctx));
    }
    isEnabled(cmd: Command<C>, ctx: C): boolean {
        return !cmd.enableWhen || cmd.enableWhen(ctx);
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
            if (c.when && !c.when(ctx)) continue;
            if (!this.isEnabled(c, ctx)) continue;
            return c;
        }
        return undefined;
    }

    async run(id: string, ctx: C): Promise<boolean> {
        const c = this.byId.get(id);
        if (!c) return false;
        if (c.when && !c.when(ctx)) return false;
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

// ================================================================ 内置命令表

export interface CmdCtx {
    hit: HitCtx;
    deps: CmdDeps;
}

export function makeCmdCtx(hit: HitCtx, deps: CmdDeps): CmdCtx {
    return { hit, deps };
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
            when: (c) => !!c.hit.sel.trimmed,
            run: (c) => writeText(c.deps, c.hit.sel.text),
        },
        {
            id: "sel.copyPair",
            title: "menu.sel.copyPair",
            sec: "sel",
            bar: true,
            when: (c) =>
                !!c.hit.sel.trimmed &&
                c.hit.sel.inChunk &&
                c.hit.chunk.counterpartAvail,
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
            when: (c) => !!c.hit.sel.trimmed && c.hit.caps.findInPane,
            run: (c) => c.deps.openFind?.(c.hit.sel.trimmed),
        },
        {
            id: "cite.card",
            title: "menu.cite.card",
            sec: "cite",
            when: (c) =>
                c.hit.cite.targetKind === "bib" &&
                !!(c.hit.cite.entryText || c.hit.cite.cardFillable),
            run: (c) => c.deps.citeCard?.(c.hit.cite),
        },
        {
            id: "cite.jump",
            title: "menu.cite.jump",
            sec: "cite",
            when: (c) => c.hit.cite.targetExists,
            run: (c) => c.deps.citeJump?.(c.hit.cite),
        },
        {
            id: "chunk.retx",
            title: "menu.chunk.retx",
            sec: "chunk",
            bar: true,
            when: (c) =>
                c.hit.caps.retx &&
                c.hit.chunk.intSeq !== null &&
                c.hit.sel.singleChunk,
            enableWhen: (c) => !c.hit.chunk.pending,
            run: (c) => {
                if (c.hit.chunk.intSeq != null)
                    c.deps.retranslate?.(c.hit.chunk.intSeq);
            },
        },
    ];
    for (const cmd of cmds) reg.upsert(cmd);
    return reg;
}
