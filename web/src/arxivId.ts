/**
 * arXiv ID 规范化工具：提供宽松匹配键归一化（canonArxivKey）与严格前缀剥离（canonStrip），
 * 供任务索引、文献引用匹配与首页输入校验共用。
 */

// 前缀剥壳组（循环至不动点——`arXiv:10.48550/arXiv.…` 链式前缀逐层剥）。
const PREFIX_RXS_LOOSE: readonly RegExp[] = [
    /^(?:https?:\/\/)?[\w.-]*arxiv\.org\/(?:abs|pdf|src|e-print|html|format)\/+/i,
    /^(?:https?:\/\/)?(?:[\w.-]+\.)?hjfy\.top\/arxiv\/+/i,
    /^https?:\/\/(?:dx\.|www\.)?doi\.org\//i,
    /^doi:\s*/i,
    /^10\.48550\/arxiv\./i,
    /^oai\s*:\s*arxiv\.org\s*:\s*/i,
    /^arxiv\s*[:.]\s*/i,
];
const PREFIX_RXS_STRICT: readonly RegExp[] = [
    /^(?:https?:\/\/)?(?:[\w.-]+\.)?arxiv\.org\/(?:abs|pdf|src|e-print|html|format)\/+/i,
    /^(?:https?:\/\/)?(?:[\w.-]+\.)?(?:ar5iv|alphaxiv)\.org\/(?:abs|pdf|html)\/+/i,
    /^https?:\/\/(?:[\w.-]+\.)?hjfy\.top\/arxiv\/+/i,
    /^https?:\/\/(?:dx\.|www\.)?doi\.org\//i,
    /^doi:\s*/i,
    /^10\.48550\/ar[Xx]iv\./,
    /^oai\s*:\s*arxiv\.org\s*:\s*/i,
    /^arxiv\s*[:.]\s*/i,
];

// 尾件剥壳组（两口径同组）
const TAILNOTE_RX = /\s*\[[^\]]{1,20}\]\s*$/; // [cs.CL] 引用尾注
const EXT_RX = /\.(?:pdf|ps|eps|dvi|gz|tgz|tar\.gz)$/i; // 下载扩展名尾（循环剥：x.tar.gz 逐层）
const VER_RX = /^(.+?)[vV](\d{1,3})$/; // 版本尾 vN（4 位+/裸 v 不吃）
// 旧形剥 class：archive(.CLASS)?/NNNNNNN → archive/NNNNNNN + archive 小写
const CLASS_RX = /^([-a-zA-Z]+)(?:\.[A-Za-z][A-Za-z-]*)?\/(\d{7})$/;

export interface CanonStrip {
    /** canon base——钉版已剥、旧形 class 已除、archive 段小写（其余大小写
        保原——匹配键的整串小写归 canonArxivKey 收口） */
    base: string;
    /** 钉版号（无 vN 尾 → null；"v03"→3、"V"→v 归一由调用方重组实现） */
    ver: number | null;
}

/**
 * canon 剥壳共用段。strict=true 换严格前缀组 + 首尾 / 同剥（提交校验
 * 口径）；缺省宽松（匹配键口径）。剥壳只管形态归一——ver 合法性
 * （v0 拒）、id 形判、era 闸全是调用方叠层。
 */
export function canonStrip(raw: string, strict = false): CanonStrip {
    // 存储拼写回流：`--` 不可能出现在合法 id 内，unfold 无歧义
    let s = raw.trim().replace(/--/g, "/");
    // 前缀循环至不动点（URL/DOI/OAI/arXiv: 可叠套）
    const pfx = strict ? PREFIX_RXS_STRICT : PREFIX_RXS_LOOSE;
    for (;;) {
        const prev = s;
        for (const rx of pfx) s = s.replace(rx, "");
        if (s === prev) break;
    }
    s = s.replace(/[?#].*$/, "");
    s = strict ? s.trim().replace(/^\/+|\/+$/g, "") : s.replace(/[\s/]+$/, "");
    s = s.replace(TAILNOTE_RX, "");
    for (;;) {
        const t = s.replace(EXT_RX, "");
        if (t === s) break;
        s = t;
    }
    let ver: number | null = null;
    const vm = VER_RX.exec(s);
    if (vm) {
        ver = Number(vm[2]);
        s = vm[1];
    }
    const cm = CLASS_RX.exec(s);
    if (cm) s = `${cm[1].toLowerCase()}/${cm[2]}`;
    return { base: s, ver };
}

/**
 * arXiv id 匹配键（双侧归一比对专用）：宽松口径剥壳 + 整串小写。
 * taskByArxiv / canonRefId / preflight 三处同键——服务端落库 arxiv_id
 * 的历史行保留 class 与大小写、canon.base 是新形，两侧都过本函数才比，
 * 两种落库形同键。坏输入只是匹配不上（不抛错）。
 */
export function canonArxivKey(raw: string | null | undefined): string {
    if (raw == null) return "";
    return canonStrip(raw).base.toLowerCase();
}

/** 剥离版本号与前缀后返回 base ID；空或无效时回退原串。 */
export function arxivBaseId(raw: string | null | undefined): string {
    if (!raw) return "";
    return canonStrip(raw).base || raw;
}

/** 提取 ``vN`` 版本标签（仅 ``ver >= 1`` 有效，否则返回空串）。 */
export function arxivVersionTag(
    raw: string | null | undefined,
    strict = false,
): string {
    if (!raw) return "";
    const { ver } = canonStrip(raw, strict);
    return ver != null && ver >= 1 ? `v${ver}` : "";
}

const ID_NEW_RX = /^(\d{2})(\d{2})\.(\d{4,5})$/;
const ID_OLD_RX = /^([a-z-]+)\/(\d{2})(\d{2})\d{3}$/;
const OLD_ARXIV_ARCHIVES = new Set([
    "hep-th",
    "hep-ph",
    "hep-ex",
    "hep-lat",
    "cs",
    "math",
    "math-ph",
    "quant-ph",
    "astro-ph",
    "cond-mat",
    "gr-qc",
    "physics",
    "stat",
    "nucl-th",
    "nucl-ex",
    "q-bio",
    "q-fin",
    "nlin",
    "solv-int",
    "patt-sol",
    "chao-dyn",
    "comp-gas",
    "adap-org",
    "alg-geom",
    "dg-ga",
    "funct-an",
    "q-alg",
    "acc-phys",
    "ao-sci",
    "atom-ph",
    "bayes-an",
    "chem-ph",
    "cmp-lg",
    "mtrl-th",
    "plasm-ph",
    "supr-con",
]);

/**
 * 用户输入 → canon arXiv id（`base` 或 `basevN`）；不可解析 → null。
 * era 闸：新形 YYMM∈[0704,UTC次月YYMM]（放宽至 UTC 次月以防跨月时区误滤，
 * 9912=2099-12 未来态仍拒——spec 「YYMM≥0704」的不可能 id 判例靠上界实现）；
 * 旧形 YYMM∈9107..9912∪0000..0703。v0/v1234 拒；v03→v3、V→v 归一。
 */
export function parseArxivId(raw: string): string | null {
    const { base: s, ver } = canonStrip(raw, true);
    if (ver !== null && ver < 1) return null; // v0 判非法（不静默去钉）

    const now = new Date();
    const nextMonth = new Date(
        Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 1, 1),
    );
    const maxYYMM =
        (nextMonth.getUTCFullYear() % 100) * 100 +
        (nextMonth.getUTCMonth() + 1);
    const nm = ID_NEW_RX.exec(s);
    if (nm) {
        const mm = Number(nm[2]);
        const yymm = Number(nm[1]) * 100 + mm;
        if (mm < 1 || mm > 12) return null;
        if (yymm < 704 || yymm > maxYYMM) return null;
    } else {
        const om = ID_OLD_RX.exec(s);
        if (!om || !OLD_ARXIV_ARCHIVES.has(om[1]!)) return null;
        const mm = Number(om[3]);
        const yymm = Number(om[2]) * 100 + mm;
        if (mm < 1 || mm > 12) return null;
        if (!(yymm >= 9107 || yymm <= 703)) return null;
    }
    return ver != null ? `${s}v${ver}` : s;
}

/** 判断两个原始 arXiv 标识是否指向同一篇论文（忽略版本、前缀与旧式 class）。 */
export function isSameArxiv(
    a: string | null | undefined,
    b: string | null | undefined,
): boolean {
    const ka = canonArxivKey(a);
    return !!ka && ka === canonArxivKey(b);
}

const EXTRACT_MAX_LEN = 240;
const ARXIV_HREF_RX =
    /^(?:https?:\/\/(?:[\w.-]+\.)?(?:(?:arxiv|ar5iv|alphaxiv)\.org\/|doi\.org\/10\.48550\/arxiv\.|hjfy\.top\/arxiv\/)|arxiv:|oai:arxiv\.org:)/i;
const ARXIV_HINT_RX = /arxiv|ar5iv|alphaxiv|hjfy\.top|10\.48550|\/\d{7}/i;
const TRAIL_PUNCT_CLASS = ".,;:!?。，；：！？、）》」』】";
const EXTRACT_STOP_CLASS = `\\s)"'”’\\[\\]>},;。，；：！？、（）【】《》「」『』`;
const EDGE_PUNCT_RX = new RegExp(
    `^[\\s("'“‘\\[<{\\《「『（【]+|[\\s)"'”’\\]>},.;:!?。，；：！？、）》」』】]+$`,
    "g",
);
const TRAIL_PUNCT_RX = new RegExp(`[${TRAIL_PUNCT_CLASS}]+$`);
const EXTRACT_URL_RX = new RegExp(
    `(?<![A-Za-z0-9+.-/:@])(?:https?:\\/\\/)?(?:[\\w.-]+\\.)?(?:arxiv\\.org\\/(?:abs|pdf|src|e-print|html|format)|(?:ar5iv|alphaxiv)\\.org\\/(?:abs|pdf|html)|hjfy\\.top\\/arxiv)\\/[^${EXTRACT_STOP_CLASS}]+`,
    "gi",
);
const EXTRACT_PREFIXED_RX = new RegExp(
    `(?:(?<![A-Za-z0-9+.-])(?:https?:\\/\\/(?:dx\\.|www\\.)?doi\\.org\\/|doi:\\s*)?10\\.48550\\/ar[Xx]iv\\.|(?<![A-Za-z0-9+.-/:@])(?:oai\\s*:\\s*arxiv\\.org\\s*:\\s*|arxiv\\s*(?::|\\.(?!org\\b))\\s*))([^${EXTRACT_STOP_CLASS}]+)`,
    "gi",
);
const EXTRACT_OLD_RX =
    /(?<![A-Za-z0-9./-])([a-zA-Z-]+(?:\.[A-Za-z][A-Za-z-]*)?\/\d{7}(?:[vV]\d{1,3})?(?:\.pdf)?)(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])/g;

export interface ArxivMatch {
    start: number;
    end: number;
    id: string;
}

/** 判断链接地址是否指向已知 arXiv 域名或协议前缀。 */
export function isArxivHref(href: string | null | undefined): boolean {
    if (!href) return false;
    return ARXIV_HREF_RX.test(href.trim());
}

function collectMatches(text: string, rx: RegExp, out: ArxivMatch[]): void {
    rx.lastIndex = 0;
    let m: RegExpExecArray | null;
    while ((m = rx.exec(text))) {
        const cand = m[0].replace(TRAIL_PUNCT_RX, "");
        const parsed = parseArxivId(cand);
        if (parsed) {
            out.push({
                start: m.index,
                end: m.index + cand.length,
                id: parsed,
            });
        }
    }
}

/**
 * 扫描纯文本中的全部合法 arXiv 引用（经 parseArxivId era 闸校验），
 * 按起始位置排序并去重重叠区间（优先更早、更长的匹配）。
 * 不匹配裸新式 `2401.12345`，避免表格、小数与版本号误报。
 */
export function findArxivMatches(
    text: string | null | undefined,
): ArxivMatch[] {
    if (!text || !ARXIV_HINT_RX.test(text)) return [];
    const hits: ArxivMatch[] = [];
    collectMatches(text, EXTRACT_URL_RX, hits);
    collectMatches(text, EXTRACT_PREFIXED_RX, hits);
    collectMatches(text, EXTRACT_OLD_RX, hits);
    if (hits.length <= 1) return hits;
    hits.sort((a, b) => a.start - b.start || b.end - a.end);
    const out: ArxivMatch[] = [hits[0]!];
    for (let i = 1; i < hits.length; i++) {
        const cur = hits[i]!;
        if (cur.start >= out[out.length - 1]!.end) out.push(cur);
    }
    return out;
}

/**
 * 从选中文本或文献条目中提取首个合法 arXiv ID（统一经 parseArxivId 校验，
 * 单一 era 闸）。默认截断 240 字符；多词散文句中的裸小数不识别，仅接受显式
 * URL / `10.48550/arXiv.` / `oai:arXiv.org:` / `arXiv:` 前缀或旧式 `archive/7digits`。
 */
export function extractArxivId(
    text: string | null | undefined,
    opts?: { maxLen?: number },
): string | null {
    if (!text) return null;
    const trimmed = text.trim();
    const maxLen = opts?.maxLen ?? EXTRACT_MAX_LEN;
    if (!trimmed || trimmed.length > maxLen) return null;

    const direct = parseArxivId(trimmed);
    if (direct) return direct;

    const unwrapped = trimmed.replace(EDGE_PUNCT_RX, "");
    if (unwrapped && unwrapped !== trimmed && !/\s/.test(unwrapped)) {
        const parsed = parseArxivId(unwrapped);
        if (parsed) return parsed;
    }

    return findArxivMatches(trimmed)[0]?.id ?? null;
}
