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
    /^https?:\/\/(?:[\w.-]+\.)?(?:ar5iv|alphaxiv)\.org\/(?:abs|pdf|html)\/+/i,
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
