/**
 * DOM / HTML 纯文本 arXiv ID 原地链接化：
 * 复用 findArxivMatches 与 isSameArxiv，保留 root.textContent 逐字节不变。
 */

import { findArxivMatches, isSameArxiv, type ArxivMatch } from "../../arxivId";

const SKIP_SEL =
    "a, code, pre, .katex, .ltx_Math, .math, [data-ph], .cite-ref, .bib-anchor, .chunk-badge, .chunk-retx, .ph-tok, mjx-container, math, svg, textarea, noscript, script, style";

/** 当 currentArxivId 晚到时，原地解包误标的自引用 a.arxiv-hit。 */
export function unlinkSelfArxiv(
    root: ParentNode,
    currentArxivId?: string | null,
): void {
    if (!currentArxivId) return;
    const doc = root.ownerDocument ?? document;
    for (const a of root.querySelectorAll<HTMLAnchorElement>(
        "a.arxiv-hit[data-arxiv-id]",
    )) {
        if (!isSameArxiv(a.dataset.arxivId, currentArxivId)) continue;
        a.replaceWith(doc.createTextNode(a.textContent ?? ""));
    }
}

export function linkifyArxivText(
    root: ParentNode,
    currentArxivId?: string | null,
): void {
    const doc = root.ownerDocument ?? document;
    const walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const pending: Array<{ node: Text; matches: ArxivMatch[] }> = [];
    let n: Node | null;
    while ((n = walker.nextNode())) {
        const tn = n as Text;
        const parent = tn.parentElement;
        if (!parent || parent.closest(SKIP_SEL)) continue;
        const raw = findArxivMatches(tn.data);
        if (!raw.length) continue;
        const matches = raw.filter((m) => !isSameArxiv(m.id, currentArxivId));
        if (matches.length) pending.push({ node: tn, matches });
    }
    for (const { node, matches } of pending) {
        const text = node.data;
        const frag = doc.createDocumentFragment();
        let last = 0;
        for (const m of matches) {
            if (m.start > last) {
                frag.appendChild(doc.createTextNode(text.slice(last, m.start)));
            }
            const a = doc.createElement("a");
            a.className = "arxiv-hit";
            a.href = `https://arxiv.org/abs/${m.id}`;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            a.dataset.arxivId = m.id;
            a.textContent = text.slice(m.start, m.end);
            frag.appendChild(a);
            last = m.end;
        }
        if (last < text.length) {
            frag.appendChild(doc.createTextNode(text.slice(last)));
        }
        node.parentNode?.replaceChild(frag, node);
    }
}
