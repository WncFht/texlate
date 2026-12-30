// @vitest-environment jsdom
// selKeymap —— attachReaderKeys 对拍 2026-09-22 键位预研 CELLS(proposed 列)
// + STACKS 层叠剧本（sIP 拦截面如实验证）。
// jsdom 无默认打字/链接导航默认动作——input/clicks 断言只取动作面。

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { attachReaderKeys, ctxName } from "../reader/cmd/keymap";

// ------------------------------------------------------------- fixture

const FIXTURE = `
<div class="tb"><button id="tbBtn" type="button">b</button></div>
<div class="findbar" id="findbar">
  <input id="fbInput" type="text"><input id="fbHl" type="checkbox">
  <button id="fbBtn" type="button">×</button></div>
<div id="scEn" class="pane" tabindex="0" data-side="original">
  <div class="pane-html-body"><div data-chunk="S1">en body text
    <a id="citeA" href="#bib.bib1">[1]</a></div></div></div>
<div id="scZh" class="pane" tabindex="0" data-side="translated">
  <div class="pane-html-body"><div data-chunk="S1" id="zhChunk">译文文本内容</div></div></div>
<input id="setInput" type="text">
<textarea id="ta"></textarea>
<select id="selEl"><option>1</option></select>
<div id="ce" contenteditable="true" tabindex="-1">editable</div>
<div class="reader-pop cite-card"><button id="cardClose" type="button">x</button></div>
<div class="kbd-help"><button type="button">h</button></div>`;

type LayerName = "cite" | "find" | "menu" | "help";
let layers: Record<LayerName, boolean>;
let log: { kind: string; [k: string]: unknown }[] = [];
let keys!: ReturnType<typeof attachReaderKeys>;

const q = (sel: string) => document.querySelector<HTMLElement>(sel)!;

const selectZh = () => {
    const t = q("#zhChunk").firstChild as Text;
    document.getSelection()!.setBaseAndExtent(t, 0, t, 4);
};
const selLen = () => document.getSelection()!.toString().length;

const resetLayers = () => {
    for (const k of Object.keys(layers) as LayerName[]) layers[k] = false;
    document.getSelection()!.removeAllRanges();
};

beforeEach(() => {
    document.body.innerHTML = FIXTURE;
    // jsdom 无 contentEditable 支持（isContentEditable undefined）——
    // 真浏览器反射 contenteditable 属性；测试面补等价属性
    Object.defineProperty(q("#ce"), "isContentEditable", {
        configurable: true,
        value: true,
    });
    layers = {
        cite: false,
        find: false,
        menu: false,
        help: false,
    };
    log = [];
    keys = attachReaderKeys({
        act: (kind, d) => log.push({ kind, ...(d as object) }),
        isOpen: (l) => layers[l as LayerName] === true,
        close: (l) => {
            if (l === "sel") document.getSelection()!.removeAllRanges();
            else layers[l as LayerName] = false;
        },
        inFindbar: (t) =>
            layers.find && !!(t as Element | null)?.closest?.(".findbar"),
        hasSelection: () => {
            const s = document.getSelection()!;
            return !s.isCollapsed && s.toString().length > 0;
        },
        onCite: (t) =>
            !!(t as Element | null)?.closest?.(
                "a[href^='#bib.'], a.cite-ref, .ltx_cite",
            ),
    });
    // FindBar 组件级 Enter → find:again（分发器让路后由输入框自己处理）
    q("#fbInput").addEventListener("keydown", (e) => {
        if (e.key === "Enter")
            log.push({ kind: "dispatch", action: "find:again" });
    });
});
afterEach(() => {
    keys.dispose();
    document.body.innerHTML = "";
});

// ------------------------------------------------------------- ctx 摆位

type Setup = () => Element | Document;
const CTX: Record<string, Setup> = {
    body: () => document.body,
    selZh: () => {
        selectZh();
        return q("#scZh");
    },
    selZhBtn: () => {
        selectZh();
        return q("#tbBtn");
    },
    viewer: () => q("#scEn"),
    fbInput: () => {
        layers.find = true;
        return q("#fbInput");
    },
    fbCheck: () => {
        layers.find = true;
        return q("#fbHl");
    },
    setInput: () => q("#setInput"),
    ta: () => q("#ta"),
    sel: () => q("#selEl"),
    ce: () => q("#ce"),
    btn: () => q("#tbBtn"),
    citeA: () => q("#citeA"),
    card: () => {
        layers.cite = true;
        return q("#cardClose");
    },
    help: () => {
        layers.help = true;
        return document.body;
    },
    menu: () => {
        layers.menu = true;
        return document.body;
    },
};

interface Cell {
    ctx: string;
    key: string;
    P: string;
    opts?: KeyboardEventInit;
    closed?: LayerName[];
    selGone?: boolean;
    prevented?: boolean;
}

// 键位预研 CELLS 的 proposed 列（input 插入/clicks 面 jsdom 无默认动作，
// 略；全 66 格动作面保留）
const CELLS: Cell[] = [
    { ctx: "body", key: "t", P: "pass" },
    { ctx: "body", key: "l", P: "noop:sel" },
    { ctx: "body", key: "c", P: "noop:sel" },
    { ctx: "body", key: "[", P: "page:-1" },
    { ctx: "body", key: "]", P: "page:+1" },
    { ctx: "body", key: "Escape", P: "pass" },
    { ctx: "selZh", key: "t", P: "pass" },
    { ctx: "selZh", key: "l", P: "sel:lookup" },
    { ctx: "selZh", key: "c", P: "sel:copy" },
    { ctx: "selZh", key: "T", P: "pass" },
    { ctx: "selZh", key: "[", P: "page:-1" },
    { ctx: "selZh", key: "Escape", P: "esc:sel", selGone: true },
    { ctx: "selZhBtn", key: "t", P: "pass" },
    { ctx: "selZhBtn", key: "c", P: "sel:copy" },
    { ctx: "fbInput", key: "t", P: "pass" },
    { ctx: "fbInput", key: "c", P: "pass" },
    { ctx: "fbInput", key: "[", P: "pass" },
    { ctx: "fbInput", key: "Enter", P: "find:again" },
    { ctx: "fbInput", key: "Escape", P: "esc:find", closed: ["find"] },
    { ctx: "fbCheck", key: "t", P: "pass" },
    { ctx: "fbCheck", key: "Escape", P: "esc:find", closed: ["find"] },
    { ctx: "body", key: "Escape", P: "esc:find", closed: ["find"] },
    { ctx: "setInput", key: "t", P: "pass" },
    { ctx: "ta", key: "l", P: "pass" },
    { ctx: "sel", key: "t", P: "pass" },
    { ctx: "ce", key: "t", P: "pass" },
    { ctx: "ce", key: "Escape", P: "pass" },
    { ctx: "setInput", key: "Escape", P: "pass" },
    { ctx: "btn", key: "t", P: "pass" },
    { ctx: "btn", key: "[", P: "page:-1" },
    { ctx: "btn", key: "Escape", P: "pass" },
    { ctx: "citeA", key: "c", P: "cite:open" },
    { ctx: "citeA", key: "t", P: "pass" },
    { ctx: "viewer", key: "t", P: "pass" },
    { ctx: "viewer", key: "[", P: "page:-1" },
    { ctx: "card", key: "Escape", P: "esc:cite", closed: ["cite"] },
    { ctx: "card", key: "c", P: "noop:sel" },
    { ctx: "help", key: "Escape", P: "esc:help", closed: ["help"] },
    { ctx: "help", key: "[", P: "pass" },
    { ctx: "help", key: "t", P: "pass" },
    { ctx: "menu", key: "Escape", P: "esc:menu", closed: ["menu"] },
    {
        ctx: "body",
        key: "t",
        P: "pass",
        opts: { ctrlKey: true },
        prevented: false,
    },
    {
        ctx: "selZh",
        key: "t",
        P: "pass",
        opts: { ctrlKey: true },
        prevented: false,
    },
    { ctx: "setInput", key: "f", P: "ui:find", opts: { ctrlKey: true } },
    { ctx: "selZh", key: "t", P: "pass", opts: { repeat: true } },
    { ctx: "viewer", key: "[", P: "page:-1", opts: { repeat: true } },
    { ctx: "selZh", key: "t", P: "pass", opts: { isComposing: true } },
    { ctx: "body", key: "ArrowLeft", P: "nav:back", opts: { altKey: true } },
    { ctx: "body", key: "Backspace", P: "pass", opts: { repeat: true } },
    { ctx: "citeA", key: "Enter", P: "pass" },
    { ctx: "body", key: "/", P: "ui:find" },
];

describe("CELLS matrix (proposed column)", () => {
    for (const c of CELLS) {
        it(`${c.ctx} + ${JSON.stringify(c.key)} → ${c.P}`, () => {
            resetLayers();
            log = [];
            // pre:'find' 格：body+Escape 但 findbar 先开着
            if (c.ctx === "body" && c.key === "Escape" && c.closed)
                layers.find = true;
            const target = CTX[c.ctx]!();
            const e = new KeyboardEvent("keydown", {
                key: c.key,
                bubbles: true,
                cancelable: true,
                ...c.opts,
            });
            target.dispatchEvent(e);
            const acts = log
                .filter((x) => x.kind === "dispatch")
                .map((x) => x.action);
            const sig = acts.filter((a) => a !== "pass");
            if (c.P === "pass") expect(sig).toEqual([]);
            else expect(sig).toEqual([c.P]);
            if (c.closed)
                for (const l of c.closed) expect(layers[l]).toBe(false);
            if (c.selGone) expect(selLen()).toBe(0);
            if (c.prevented === false) expect(e.defaultPrevented).toBe(false);
        });
    }
});

// ------------------------------------------------------------- STACKS

describe("STACKS — Esc 层叠剧本（每 Esc 恰塌一层）", () => {
    const escSeq = (open: LayerName[], opts: { focusBody?: boolean } = {}) => {
        resetLayers();
        log = [];
        for (const l of open) layers[l] = true;
        const target = opts.focusBody ? document.body : q("#fbInput");
        const seq: string[][] = [];
        let consumed = 0;
        for (let i = 0; i < 2; i++) {
            target.dispatchEvent(
                new KeyboardEvent("keydown", {
                    key: "Escape",
                    bubbles: true,
                    cancelable: true,
                }),
            );
            const evs = log
                .filter(
                    (x) =>
                        x.kind === "dispatch" &&
                        x.key === "Escape" &&
                        String(x.action).startsWith("esc:"),
                )
                .map((x) => String(x.action).slice(4));
            seq.push([...new Set(evs.slice(consumed))]);
            consumed = evs.length;
        }
        return seq;
    };

    it("cite+help → [[cite],[help]]", () => {
        expect(escSeq(["cite", "help"], { focusBody: true })).toEqual([
            ["cite"],
            ["help"],
        ]);
    });
    it("menu+help → [[menu],[help]]（legacy 双塌修复点）", () => {
        expect(escSeq(["menu", "help"], { focusBody: true })).toEqual([
            ["menu"],
            ["help"],
        ]);
    });
    it("cite+find(focus body) → [[cite],[find]]", () => {
        expect(escSeq(["cite", "find"], { focusBody: true })).toEqual([
            ["cite"],
            ["find"],
        ]);
    });
    it("cite+find(focus fb) → [[cite],[find]]（findbar 内 Esc 尊重 EscStack cite > find）", () => {
        expect(escSeq(["cite", "find"])).toEqual([["cite"], ["find"]]);
    });
});

// ------------------------------------------------------------- ctxName

describe("ctxName", () => {
    it("maps repo class vocab to ctx labels", () => {
        expect(ctxName(document.body)).toBe("body");
        expect(ctxName(q("#fbInput"))).toBe("fbInput");
        expect(ctxName(q("#fbHl"))).toBe("fbCheck");
        expect(ctxName(q("#fbBtn"))).toBe("fbBtn");
        expect(ctxName(q("#cardClose"))).toBe("cardBtn");
        expect(ctxName(q(".kbd-help button"))).toBe("helpOv");
        expect(ctxName(q("#ce"))).toBe("ce");
        expect(ctxName(q("#ta"))).toBe("ta");
        expect(ctxName(q("#selEl"))).toBe("sel");
        expect(ctxName(q("#setInput"))).toBe("input");
        expect(ctxName(q("#scEn"))).toBe("viewer");
        expect(ctxName(q("#citeA"))).toBe("citeA");
        expect(ctxName(q("#tbBtn"))).toBe("btn");
    });
});
