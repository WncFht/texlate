/**
 * 句级文本切分模块：提供中文正则分句（splitZh，保护缩写/公式/占位符）、
 * 英文 Intl.Segmenter 分句（splitEn）与可见句长统计（sentLen）。
 */

// ------------------------------------------------------------------ 类型

export type SaSide = "en" | "zh";
/** 句区间（半开 [start,end)，拼接文本坐标） */
export type SentSpan = readonly [number, number];

// ------------------------------------------------------------------ 共享学术缩写词表

/** 共享学术缩写词表（全小写、不含尾点），供中英文分句共用 */
const ACADEMIC_ABBREVS = new Set(
    (
        "fig figs sec secs sect tab tabs eq eqs eqn eqns thm thms lem lemm " +
        "prop cor coro def defn app apps alg algs ref refs no nos cf vs " +
        "dr mr mrs ms prof st sr jr etc vol ch p pp proc conf jour trans " +
        "approx ibid dept univ al et resp etal assoc inc ltd " +
        "jan feb mar apr jun jul aug sep sept oct nov dec"
    ).split(" "),
);

/** 多点缩写形态（如 e.g. / i.e. / w.r.t. / i.i.d. / a.k.a. / s.t. / U.S. / Ph.D.） */
const MULTIDOT_ABBREV_RX = /^(?:[A-Za-z]{1,3}\.)+[A-Za-z]{1,3}$/;

// ------------------------------------------------------------------ 中文正则分句

const ZH_TERM_RUN_RX = /[。！？!?…]+["'’”』」》）)\]】>]*/g;
const ZH_ASCII_DOT_RX = /\.["'’”』」》）)\]】>]*(?=\s|$)/g;
const ZH_ABBREV_TAIL_RX = /[A-Za-z][A-Za-z.]*$/;
const ZH_VERSION_TAIL_RX = /(?:^|[^A-Za-z0-9])[vV]\d+$/;
const ZH_TRAIL_WS_RX = /[ \t\n\r\u00a0\u3000]/;
/** 保护区——[[..]] token / $..$/$$..$$ / \(...\)\[...\] / URL 整段跳过 */
const ZH_GUARD_RX =
    /\[\[[A-Za-z_]+\d*\]\]|\$\$[^$]*\$\$|\$[^$\n]*\$|\\\([^)]*\\\)|\\\[[^\]]*\\\]|https?:\/\/\S+/g;

/**
 * 判断 text[i]=='.' 是否应抑制切句：
 * 1. ASCII 省略号（.. / ...）与小数/版本号（\d.\d、v2.）；
 * 2. 多点学术缩写（e.g./i.e./w.r.t./i.i.d./a.k.a./s.t.）与共享学术缩写词表；
 * 3. 人名首字母缩写（如 J. Smith）。
 * 不再无条件吞掉任意 1–3 字母词（如 AI.）或句末数字（如 79.2. / 见表 1.）。
 */
function zhAbbrevDot(text: string, i: number): boolean {
    if (i > 0 && text[i - 1] === ".") return true;
    if (i + 1 < text.length && /\d/.test(text[i + 1]!)) return true;
    const before = text.slice(Math.max(0, i - 48), i);
    if (ZH_VERSION_TAIL_RX.test(before)) return true;
    const m = ZH_ABBREV_TAIL_RX.exec(before);
    if (!m) return false;
    const w = m[0];
    if (w.includes(".") && MULTIDOT_ABBREV_RX.test(w)) return true;
    if (ACADEMIC_ABBREVS.has(w.toLowerCase())) return true;
    if (
        w.length === 1 &&
        /^[A-Z]$/.test(w) &&
        /^\s+[A-Z](?:[a-z]+|\.)/.test(text.slice(i + 1, i + 16))
    )
        return true;
    return false;
}

/** zh 文本 → 句区间表（含句尾空白吸收）。切点=CJK 终止符 run 尾或合规
    ASCII '.' 尾；{} 深度>0 与 \\ 转义双跳与 sentence_ends 同口径。 */
export function splitZh(text: string): SentSpan[] {
    const n = text.length;
    // 括号深度图——逐字符扫，\\ 双跳（sentence_ends 同则）
    const depthAt = new Array<number>(n + 1).fill(0);
    let depth = 0;
    let i = 0;
    while (i < n) {
        const c = text[i]!;
        if (c === "\\") {
            depthAt[i + 1] = depth;
            if (i + 2 <= n) depthAt[i + 2] = depth;
            i += 2;
            continue;
        }
        if (c === "{") depth++;
        else if (c === "}") depth = Math.max(0, depth - 1);
        depthAt[i + 1] = depth;
        i++;
    }
    // 保护区区间表
    const guards: [number, number][] = [];
    ZH_GUARD_RX.lastIndex = 0;
    for (let m = ZH_GUARD_RX.exec(text); m; m = ZH_GUARD_RX.exec(text))
        guards.push([m.index, m.index + m[0].length]);
    const inGuard = (p: number) => guards.some(([s, e]) => s <= p && p < e);

    const cuts = new Set<number>();
    for (const [rx, isDot] of [
        [ZH_TERM_RUN_RX, false],
        [ZH_ASCII_DOT_RX, true],
    ] as const) {
        rx.lastIndex = 0;
        for (let m = rx.exec(text); m; m = rx.exec(text)) {
            if (inGuard(m.index)) continue;
            if (depthAt[m.index]! > 0) continue;
            if (isDot && zhAbbrevDot(text, m.index)) continue;
            // 句中双省略号（……）紧接非空白续文（且无闭引号）不切；句末/后接空白/带闭引号或单 … 照切
            if (
                !isDot &&
                /^…{2,}$/.test(m[0]) &&
                m.index + m[0].length < n &&
                !/\s/.test(text[m.index + m[0].length]!)
            ) {
                continue;
            }
            cuts.add(m.index + m[0].length);
        }
    }
    const spans: SentSpan[] = [];
    let prev = 0;
    for (const c of [...cuts].sort((a, b) => a - b)) {
        // 吸收界后空白/换行（含 \r、NBSP、全角空格）入前句
        let e = c;
        while (e < n && ZH_TRAIL_WS_RX.test(text[e]!)) e++;
        if (text.slice(prev, c).trim()) spans.push([prev, e]);
        prev = e;
    }
    if (text.slice(prev, n).trim()) spans.push([prev, n]);
    return spans;
}

// ------------------------------------------------------------------ 英文 Intl 分句

const enSeg = new Intl.Segmenter("en", { granularity: "sentence" });

/** 扁平化：\n 等长换空格——Intl 在 \n 处乱切（RAW 4571 vs flat 4025），
    等长替换保偏移映射不变。 */
const flatOf = (text: string): string => text.replace(/\n/g, " ");

const EN_CLOSER_CH_RX = /["'’”』」》）)\]】>*\s]/;
const EN_TAIL_WORD_RX = /[A-Za-z][A-Za-z.]*$/;
const EN_CLOSING_NUM_BREAK_RX = /[)\]]\.\s+(?=\d)/g;

/** 提取前段去除尾闭符/空白后的有界尾窗（≤64 字符），避免长句重复切片与正则回溯 */
function prevSegTail(flat: string, start: number, end: number): string {
    let e = end;
    while (e > start && EN_CLOSER_CH_RX.test(flat[e - 1]!)) e--;
    const lo = Math.max(start, e - 64);
    return flat.slice(lo, e);
}

/** 称谓缩写：始终与后接姓名/词合并 */
const EN_TITLE_ABBREV = new Set([
    "dr",
    "mr",
    "mrs",
    "ms",
    "prof",
    "st",
    "sr",
    "jr",
]);

/** 支持附录/标号字母续接的学术标签缩写子集（如 App. A / Sec. B / Fig. A1） */
const EN_LABEL_ABBREVS = new Set(
    (
        "fig figs sec secs sect tab tabs eq eqs eqn eqns thm thms lem lemm " +
        "prop cor coro def defn app apps alg algs ch"
    ).split(" "),
);

/** 非编号类学术缩写：仅在后接小写续文时合并，绝不吞并句首 A / I / 2× / BERT */
const EN_NON_NUMBERED_ABBREVS = new Set(
    (
        "etc ibid inc ltd cf vs resp etal assoc dept univ proc conf jour " +
        "trans approx"
    ).split(" "),
);

/** 必然引出下文、不作句尾的多点缩写 */
const EN_INTRO_MULTIDOT = new Set(["e.g", "i.e", "w.r.t", "a.k.a", "s.t"]);

/** 常见英文句首词（用于区分 "in the U.S. We..." / "are i.i.d. The..." 与专名/姓氏续接） */
const EN_SENT_STARTERS = new Set(
    (
        "we the this these those it in for however moreover furthermore " +
        "therefore thus hence consequently finally next first second third " +
        "our they he she there here such note as by on at to from with " +
        "after before since while although though because when where if " +
        "unless table figure section theorem lemma proposition corollary " +
        "equation algorithm appendix all both each every many most some " +
        "several no none one two another other similarly additionally " +
        "specifically importantly notably interestingly unfortunately " +
        "fortunately empirically theoretically formally informally " +
        "intuitively concretely overall indeed still yet but and or so " +
        "then now let consider suppose assume recall observe given"
    ).split(" "),
);

/**
 * 英文碎片后并判定：
 * - 闭括号/方括号加句点（如 (Liu et al., 2024a). / (1.2).）永不误并；
 * - 多点缩写仅识别合规形态（排除 github.com. / train.py.），区分引出型与可作句尾型；
 * - 单字母人名首字母（J. Smith / A. B. C.）不拆；
 * - 标签类学术缩写（EN_LABEL_ABBREVS）支持数字/占位/附录字母（要求数字后缀或首字母大写缩写，排除全大写缩略词 BERT）；
 * - 非编号类缩写（EN_NON_NUMBERED_ABBREVS）仅在小写续文时合并。
 */
function enFragTail(seg: string, next: string, rest: string): boolean {
    if (!seg.endsWith(".")) return false;
    const core = seg.slice(0, -1).trimEnd();
    if (!core || /[)\]]$/.test(core)) return false;

    const tail = EN_TAIL_WORD_RX.exec(core.slice(-48))?.[0] ?? "";
    if (!tail) return false;

    if (tail.includes(".") && MULTIDOT_ABBREV_RX.test(tail)) {
        const lowDot = tail.toLowerCase();
        if (EN_INTRO_MULTIDOT.has(lowDot)) return true;
        if (!/^\p{Lu}/u.test(next)) return true;
        const nextWord = /^[A-Z][a-z]*/.exec(next)?.[0]?.toLowerCase() ?? "";
        if (/\s/.test(core) && EN_SENT_STARTERS.has(nextWord)) return false;
        return true;
    }

    const low = tail.toLowerCase();
    if (EN_TITLE_ABBREV.has(low)) return true;

    if (tail.length === 1 && /^[A-Z]$/.test(tail)) {
        // 下接小写续文，或后接另一首字母缩写且其后仍有续词（如 A. B. C. wrote / A. B. Smith，排除孤立两句 "A. B."）
        if (/^\p{Ll}/u.test(next)) return true;
        if (/^[A-Z]\.\s+[A-Za-z]/.test(rest)) return true;
        // 下接首字母大写姓氏（排除常见句首词，避免误并 "Appendix A. We..."）
        const nextWord = /^[A-Z][a-z]+/.exec(next)?.[0];
        if (nextWord && !EN_SENT_STARTERS.has(nextWord.toLowerCase())) {
            return true;
        }
        return false;
    }

    if (EN_NON_NUMBERED_ABBREVS.has(low)) {
        return /^\p{Ll}/u.test(next);
    }

    if (EN_LABEL_ABBREVS.has(low)) {
        if (/^(?:\[\[|\(?\d|\[\d|\p{Ll}|[A-Z](?:\d|\.\d))/u.test(next)) {
            return true;
        }
        return /^[A-Z]/.test(tail) && /^[A-Z](?![A-Za-z])/.test(next);
    }

    if (ACADEMIC_ABBREVS.has(low)) {
        return /^(?:\[\[|\(?\d|\[\d|\p{Ll})/u.test(next);
    }

    return false;
}

/** 补切 Intl.Segmenter 在 "). 2×" / "]. 2024" 等闭括号句点+数字句首处漏切的问题 */
function splitClosingNumBreaks(
    flat: string,
    s: number,
    e: number,
    out: SentSpan[],
): void {
    const sub = flat.slice(s, e);
    EN_CLOSING_NUM_BREAK_RX.lastIndex = 0;
    let prev = 0;
    for (
        let m = EN_CLOSING_NUM_BREAK_RX.exec(sub);
        m;
        m = EN_CLOSING_NUM_BREAK_RX.exec(sub)
    ) {
        const cut = m.index + m[0].length;
        if (sub.slice(prev, cut).trim()) out.push([s + prev, s + cut]);
        prev = cut;
    }
    if (sub.slice(prev).trim()) out.push([s + prev, e]);
}

/** en 文本 → 句区间表（ws-only segment 剔除 + 闭括号数字句补切 + 碎片后并）。 */
export function splitEn(text: string): SentSpan[] {
    const flat = flatOf(text);
    const raw: SentSpan[] = [];
    for (const s of enSeg.segment(flat)) {
        const e = s.index + s.segment.length;
        if (flat.slice(s.index, e).trim()) {
            splitClosingNumBreaks(flat, s.index, e, raw);
        }
    }
    const out: SentSpan[] = [];
    let carry: number | null = null; // 纯占位片起点——并下句
    for (const [s, e] of raw) {
        const st: number = carry ?? s;
        carry = null;
        const segText = flat.slice(s, e);
        const nxt = segText.trimStart().slice(0, 64);
        const rest = flat
            .slice(s, Math.min(flat.length, s + 64))
            .trimStart();
        if (sentLen(segText) === 0) {
            // 若前句以学术缩写收尾（如 "See Fig. " + "[[REF_1]] "），直接并入前句
            if (out.length) {
                const prev = out[out.length - 1]!;
                const pseg = prevSegTail(flat, prev[0], prev[1]);
                if (enFragTail(pseg, nxt, rest)) {
                    out[out.length - 1] = [prev[0], e];
                    continue;
                }
            }
            carry = st; // 整片只含掩码占位符——无独立句格
            continue;
        }
        if (out.length) {
            const prev = out[out.length - 1]!;
            const pseg = prevSegTail(flat, prev[0], prev[1]);
            if (enFragTail(pseg, nxt, rest)) {
                out[out.length - 1] = [prev[0], e];
                continue;
            }
        }
        out.push([st, e]);
    }
    if (carry != null) {
        const lastE = raw[raw.length - 1]![1];
        // 末位残片并回末句（全占位文本防御：无句则自成片）
        if (out.length) out[out.length - 1] = [out[out.length - 1]![0], lastE];
        else out.push([carry, lastE]);
    }
    return out;
}

/** 掩码 token——对位长度只计可见文本（en_len/zh_len 同口径） */
const PH_RX =
    /\[\[[A-Z][A-Z_]*(?:_?\d+)?\]\]|\[\[__TEXLATE_[A-Z_]+_LIT\d+__\]\]|⟪[A-Z]\d+⟫/g;

/** 对位长度：去掩码、去全部空白。 */
export const sentLen = (s: string): number =>
    s.replace(PH_RX, " ").replace(/\s+/g, "").length;

/** 统一 EN+ZH 分句入口（sentinject / cmd/cursor / cite/usages 唯一事实源）。 */
export function splitSentences(text: string, lang: SaSide): SentSpan[] {
    return lang === "zh" ? splitZh(text) : splitEn(text);
}
