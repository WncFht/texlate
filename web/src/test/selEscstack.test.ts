// selEscstack —— Esc 层栈单塌语义（统一 8 层：lightbox > card > find > refs > sidebar > help > sel > sent）。

import { describe, expect, it } from "vitest";
import { EscStack, ESC_ORDER, type EscLayer } from "../reader/cmd/keymap";

const mk = () => {
    const stack = new EscStack();
    const closed: EscLayer[] = [];
    const layers = new Map<EscLayer, boolean>();
    const openFlag = (l: EscLayer) =>
        stack.push(l, { close: () => closed.push(l) });
    const openQuery = (l: EscLayer) => {
        layers.set(l, true);
        stack.bind(l, {
            isOpen: () => layers.get(l) === true,
            close: () => {
                layers.set(l, false);
                closed.push(l);
            },
        });
    };
    return { stack, closed, layers, openFlag, openQuery };
};

describe("EscStack single-collapse", () => {
    it("empty stack → collapseTop null", () => {
        expect(new EscStack().collapseTop()).toBeNull();
    });
    it("one Esc collapses exactly one layer (flag model)", () => {
        const { stack, closed, openFlag } = mk();
        openFlag("sidebar");
        openFlag("help");
        expect(stack.collapseTop()).toEqual({
            layer: "sidebar",
            consumed: true,
        });
        expect(closed).toEqual(["sidebar"]);
        expect(stack.collapseTop()).toEqual({ layer: "help", consumed: true });
        expect(stack.collapseTop()).toBeNull();
        expect(closed).toEqual(["sidebar", "help"]);
    });
    it("priority order beats open order (card opened before help)", () => {
        const { stack, closed, openFlag } = mk();
        openFlag("help");
        openFlag("card");
        expect(stack.top()).toBe("card");
        stack.collapseTop();
        expect(closed).toEqual(["card"]);
        expect(stack.top()).toBe("help");
    });
    it("card+help → [[card],[help]]", () => {
        const { stack, openQuery } = mk();
        openQuery("card");
        openQuery("help");
        expect([
            stack.collapseTop()?.layer,
            stack.collapseTop()?.layer,
        ]).toEqual(["card", "help"]);
    });
    it("find+refs+sidebar+help collapse strictly top-down", () => {
        const { stack, openQuery } = mk();
        openQuery("help");
        openQuery("sidebar");
        openQuery("refs");
        openQuery("find");
        expect([
            stack.collapseTop()?.layer,
            stack.collapseTop()?.layer,
            stack.collapseTop()?.layer,
            stack.collapseTop()?.layer,
        ]).toEqual(["find", "refs", "sidebar", "help"]);
    });
    it("card+find → [[card],[find]]", () => {
        const { stack, openQuery } = mk();
        openQuery("card");
        openQuery("find");
        expect([
            stack.collapseTop()?.layer,
            stack.collapseTop()?.layer,
        ]).toEqual(["card", "find"]);
    });
    it("query-model isOpen is live — closed layers are skipped", () => {
        const { stack, layers, openQuery } = mk();
        openQuery("card");
        openQuery("find");
        layers.set("card", false);
        expect(stack.top()).toBe("find");
        expect(stack.openLayers()).toEqual(["find"]);
    });
    it("push disposer pops the layer", () => {
        const stack = new EscStack();
        const d1 = stack.push("sidebar");
        stack.push("help");
        d1();
        expect(stack.top()).toBe("help");
        expect(stack.isOpen("sidebar")).toBe(false);
    });
    it("flag-model: collapseTop turns flag off (isOpen false after collapse)", () => {
        const stack = new EscStack();
        stack.push("card");
        stack.collapseTop();
        expect(stack.isOpen("card")).toBe(false);
        expect(stack.top()).toBeNull();
    });
    it("ESC_ORDER exposes the canonical priority", () => {
        expect([...ESC_ORDER]).toEqual([
            "lightbox",
            "card",
            "find",
            "refs",
            "sidebar",
            "help",
            "sel",
            "sent",
        ]);
    });
});
