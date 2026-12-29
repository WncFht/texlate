// cleanCopyText —— PDF 纯文本复制清洗与占位符展开纯逻辑层（零依赖）。

// 与后端 texlate.core.models.PH_RX 同口径。
export const PH_TOKEN_EXACT_RX = /\[\[[A-Z_]+_\d+\]\]/g;
const PH_TOKEN_PROBE = /\[\[[A-Z_]+_\d+\]\]/;

// CJK 统一表意文字（含 Ext-A/兼容表意）、假名、谚文与常见全角/CJK 标点（不含西文弯引号与破折号）。
const CJK_OR_PUNCT =
    "[\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff\\u3040-\\u30ff\\uac00-\\ud7af\\u3001-\\u303f\\uff01-\\uff65]";
const CJK_NL_RX = new RegExp(`(${CJK_OR_PUNCT})\\n(${CJK_OR_PUNCT})`, "g");
const CJK_SPACE_RX = new RegExp(
    `(${CJK_OR_PUNCT})[ \\t]+(${CJK_OR_PUNCT})`,
    "g",
);

const MAX_UNMASK_ROUNDS = 16;

function collapseIteratively(s: string, rx: RegExp): string {
    let cur = s;
    for (;;) {
        const next = cur.replace(rx, "$1$2");
        if (next === cur) return cur;
        cur = next;
    }
}

/**
 * 清洗从 PDF 文本层复制的纯文本：
 * 1. 剥除 NUL、统一换行符并做 NFC 归一化；
 * 2. 保留段落空行（\n{2,} → \n\n）；
 * 3. 段内单换行：英文连字符断词直拼、CJK/CJK 标点相邻直拼、其余转单空格；
 * 4. 迭代折叠段内 CJK/CJK 标点之间的伪空格，保留 ASCII 词间空格与公式间距。
 */
export function cleanPdfCopyText(raw: string): string {
    if (!raw) return "";
    const normalized = raw
        .replaceAll("\0", "")
        .replace(/\r\n?/g, "\n")
        .normalize("NFC");
    if (!normalized) return "";

    return normalized
        .split(/[ \t]*\n(?:[ \t]*\n)+[ \t]*/)
        .map((para) => {
            let p = para.replace(/[ \t]*\n[ \t]*/g, "\n");
            p = p.replace(/([A-Za-z])-\n([a-z])/g, "$1$2");
            p = collapseIteratively(p, CJK_NL_RX);
            p = p.replace(/\n/g, " ");
            return collapseIteratively(p, CJK_SPACE_RX);
        })
        .join("\n\n");
}

/**
 * 将 chunk 原文/译文中的 [[PH_n]] 占位符按 ph 映射展开，并清理未解析占位符与 [[SL]]/[[PL]] 标记。
 */
export function unmaskPlainChunk(
    text: string,
    ph?: Record<string, string>,
): string {
    let out = text;
    if (ph) {
        for (let i = 0; i < MAX_UNMASK_ROUNDS; i++) {
            const next = out.replace(PH_TOKEN_EXACT_RX, (tok) =>
                Object.hasOwn(ph, tok) ? ph[tok]! : tok,
            );
            if (next === out) break;
            out = next;
        }
    }
    if (PH_TOKEN_PROBE.test(out)) {
        out = out.replace(/[ \t]*(?:\[\[[A-Z_]+_\d+\]\][ \t]*)+/g, (m) => {
            const lead = m.startsWith(" ") || m.startsWith("\t");
            const trail = m.endsWith(" ") || m.endsWith("\t");
            return lead && trail ? " " : "";
        });
    }
    return out
        .replace(/\[\[PL\]\]/g, "\n\n")
        .replace(/\[\[SL\]\]/g, "\n")
        .trim();
}
