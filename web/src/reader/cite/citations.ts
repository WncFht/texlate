// citations —— 权威 bib.json 内存索引与规范键映射（单一前端事实源）。
// 所有解析/抽取统一收归后端 src/texlate/compile/bib.py → bib.json。

import type {
    BibDoc,
    BibEntry as ApiBibEntry,
    BibSource,
    RefMeta,
} from "../../api/client";
import { canonArxivKey } from "../../arxivId";

export type { BibDoc, BibSource, RefMeta };

export interface BibEntry extends ApiBibEntry {
    /** 文献表序号（由 bib.json 数组序派生，1-based） */
    order: number;
}

export interface BibIndex {
    lookup(keyOrDest: string): BibEntry | undefined;
    entries(): BibEntry[];
    readonly size: number;
}

const KEY_PREFIX_RX = /^(?:cite\.(?:\d+@)?|bib\.)/i;
const TEX_HEX_RUN_RX = /(?:\^\^[0-9a-f]{2})+/gi;

function decodeTexHex(s: string): string {
    if (!s.includes("^^")) return s;
    const dec = new TextDecoder("utf-8", { fatal: true });
    return s.replace(TEX_HEX_RUN_RX, (run) => {
        const bytes = new Uint8Array(run.length / 4);
        for (let i = 0; i < bytes.length; i++) {
            bytes[i] = parseInt(run.slice(i * 4 + 2, i * 4 + 4), 16);
        }
        try {
            return dec.decode(bytes);
        } catch {
            return run;
        }
    });
}

/** 剥离 cite.（含 biblatex cite.0@）或 bib. 前缀并解码 TeX ^^xx UTF-8 转义。 */
export function canonCiteKey(raw: string): string {
    return decodeTexHex(raw.trim().replace(KEY_PREFIX_RX, ""));
}

/** arXiv 匹配键归一化（复用 arxivId.ts 单源）。 */
export const canonRefId = canonArxivKey;

export function createBibIndex(doc: BibDoc | null | undefined): BibIndex {
    const list: BibEntry[] = [];
    const exact = new Map<string, BibEntry>();
    const lower = new Map<string, BibEntry>();
    for (const raw of doc?.entries ?? []) {
        if (!raw.key) continue;
        const entry: BibEntry = { ...raw, order: list.length + 1 };
        list.push(entry);
        if (!exact.has(entry.key)) exact.set(entry.key, entry);
        const ck = canonCiteKey(entry.key);
        if (ck && !exact.has(ck)) exact.set(ck, entry);
        const lk = ck.toLowerCase();
        if (lk && !lower.has(lk)) lower.set(lk, entry);
    }
    return {
        get size() {
            return list.length;
        },
        lookup(keyOrDest) {
            if (!keyOrDest) return undefined;
            const hit = exact.get(keyOrDest);
            if (hit) return hit;
            const ck = canonCiteKey(keyOrDest);
            if (!ck) return undefined;
            return exact.get(ck) ?? lower.get(ck.toLowerCase());
        },
        entries() {
            return list;
        },
    };
}
