// @vitest-environment jsdom
// TaskList U5/U8：搜索 + 筛选 chips + 活动置顶分组 + 批量瘦身/删除已结束；
// 行内 ⏻ 取消（在途）/ ↻ 重试（可重试终态）/ ⚙ 设置链（needs_auth）。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
    cancel: vi.fn(),
    retry: vi.fn(),
    files: vi.fn(),
    slimTasks: vi.fn(),
    remove: vi.fn(),
    resetLive: vi.fn(),
    refresh: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
    const mod = await importOriginal<typeof import("../api/client")>();
    return {
        ...mod,
        api: {
            ...mod.api,
            cancel: mocks.cancel,
            retry: mocks.retry,
            files: mocks.files,
            slimTasks: mocks.slimTasks,
        },
    };
});

vi.mock("../stores/tasks", () => ({
    taskStore: {
        remove: mocks.remove,
        resetLive: mocks.resetLive,
        refresh: mocks.refresh,
        artifacts: () => undefined,
    },
}));

import type { TaskSnapshot } from "../api/client";
import { primaryEdition } from "../library";
import { resetTaskListUiState } from "../components/TaskList";
import { settingsStore } from "../stores/settings";
import { toast } from "../stores/toastStore";
import { colonJoin, t } from "../i18n";
import { flush, snap } from "./_taskkit";
import { renderList as mountList } from "./_taskdom";
import "./helpers";

let dispose: (() => void) | undefined;
let root: HTMLDivElement;

const rows = () => [...root.querySelectorAll(".task-row")];
const titles = () =>
    [...root.querySelectorAll(".task-title")].map((x) => x.textContent);
const click = (el: Element) =>
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));

const seed: TaskSnapshot[] = [
    snap("a2", { title: "done beta", created_at: 1_700_000_100 }),
    snap("a1", { title: "active alpha", status: "translating", progress: 40 }),
    snap("a3", { title: "fault gamma", status: "fault" }),
    snap("a4", { title: "auth delta", status: "needs_auth" }),
    snap("a5", { title: "done epsilon", created_at: 1_700_000_200 }),
];

beforeEach(() => {
    resetTaskListUiState();
    toast.clear();
    root = document.createElement("div");
    document.body.appendChild(root);
    mocks.cancel.mockReset().mockResolvedValue({ task_id: "x" });
    mocks.retry.mockReset().mockResolvedValue({ task_id: "x" });
    mocks.files.mockReset().mockResolvedValue({ artifacts: {} });
    mocks.slimTasks
        .mockReset()
        .mockResolvedValue({ slimmed: 2, freed_bytes: 1_500_000 });
    mocks.remove.mockReset().mockResolvedValue(undefined);
    mocks.resetLive.mockReset();
    mocks.refresh.mockReset();
});

afterEach(() => {
    dispose?.();
    dispose = undefined;
    root?.remove();
    toast.clear();
    resetTaskListUiState();
    vi.restoreAllMocks();
});

const renderList = (tasks = seed) => {
    dispose = mountList(tasks, root);
};

describe("U5：搜索 + 筛选 + 活动置顶", () => {
    it("默认全量：活动任务排最前，终态按时间新→旧", () => {
        renderList();
        expect(titles()[0]).toBe("active alpha");
        expect(rows()).toHaveLength(5);
    });

    it("搜索子串过滤（标题/ID 命中）", async () => {
        renderList();
        const inp = root.querySelector(".task-search") as HTMLInputElement;
        inp.value = "epsilon";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        await flush();
        expect(titles()).toEqual(["done epsilon"]);

        // task_id 命中同一 hay 串（title 不含该子串——走的是 ID 臂）
        inp.value = "a5";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        await flush();
        expect(titles()).toEqual(["done epsilon"]);
    });

    it("筛选 chips：进行中/已完成/异常", async () => {
        renderList();
        const chip = (label: string) =>
            [...root.querySelectorAll(".task-chip")].find((b) =>
                b.textContent?.startsWith(label),
            )!;
        click(chip(t.home.fActive));
        await flush();
        expect(titles()).toEqual(["active alpha"]);
        click(chip(t.home.fDone));
        await flush();
        expect(titles()).toEqual(["done epsilon", "done beta"]);
        click(chip(t.home.fFailed));
        await flush();
        expect(titles()).toEqual(["fault gamma", "auth delta"]);
        click(chip(t.home.fAll));
        await flush();
        expect(rows()).toHaveLength(5);
    });

    it("无匹配出空态文案", async () => {
        renderList();
        const inp = root.querySelector(".task-search") as HTMLInputElement;
        inp.value = "zzz";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        await flush();
        expect(root.querySelector(".task-empty")?.textContent).toContain(
            t.home.searchEmpty,
        );
    });

    it("模块级筛选/搜索/滚动位跨卸载保留，resetTaskListUiState 可复位", async () => {
        const scroller = document.createElement("main");
        scroller.className = "page";
        root.appendChild(scroller);
        dispose = mountList(seed, scroller);

        const chip = [...scroller.querySelectorAll(".task-chip")].find((b) =>
            b.textContent?.startsWith(t.home.fDone),
        )!;
        click(chip);
        const inp = scroller.querySelector(".task-search") as HTMLInputElement;
        inp.value = "epsilon";
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        scroller.scrollTop = 180;
        scroller.dispatchEvent(new Event("scroll"));
        await flush();

        expect(titles()).toEqual(["done epsilon"]);
        dispose();

        // 重挂新实例：筛选、搜索与 scrollTop 均保留
        dispose = mountList(seed, scroller);
        await flush();
        expect(
            (scroller.querySelector(".task-search") as HTMLInputElement).value,
        ).toBe("epsilon");
        expect(titles()).toEqual(["done epsilon"]);
        expect(scroller.scrollTop).toBe(180);

        // 显式复位后清空
        dispose();
        resetTaskListUiState();
        dispose = mountList(seed, scroller);
        await flush();
        expect(
            (scroller.querySelector(".task-search") as HTMLInputElement).value,
        ).toBe("");
        expect(rows()).toHaveLength(5);
    });
});

describe("U8：行内快捷臂", () => {
    it("在途行有 ⏻ 取消钮 → ConfirmDialog 确认后 api.cancel", async () => {
        renderList();
        const row = [...root.querySelectorAll(".task-wrap")].find((w) =>
            w.textContent?.includes("active alpha"),
        )!;
        const btn = row.querySelector(".task-act") as HTMLButtonElement;
        expect(btn.getAttribute("aria-label")).toBe(t.home.cancelTask);
        click(btn);
        await flush();
        const confirmBtn = document.body.querySelector(
            "dialog.tx-dialog .tx-confirm-foot .btn-primary",
        )!;
        click(confirmBtn);
        await flush();
        expect(mocks.cancel).toHaveBeenCalledWith("a1");
    });

    it("⏻ ConfirmDialog 取消 → 不调 api.cancel", async () => {
        renderList();
        const row = [...root.querySelectorAll(".task-wrap")].find((w) =>
            w.textContent?.includes("active alpha"),
        )!;
        click(row.querySelector(".task-act") as HTMLButtonElement);
        await flush();
        const cancelBtn = document.body.querySelector(
            "dialog.tx-dialog .tx-confirm-foot .btn-ghost",
        )!;
        click(cancelBtn);
        await flush();
        expect(mocks.cancel).not.toHaveBeenCalled();
    });

    it("fault 行有 ↻ 重试钮 → 迷你菜单选「重试」→ api.retry + resetLive(pin:false) 重订阅", async () => {
        renderList();
        const row = [...root.querySelectorAll(".task-wrap")].find((w) =>
            w.textContent?.includes("fault gamma"),
        )!;
        const btn = row.querySelector(".task-act") as HTMLButtonElement;
        expect(btn.getAttribute("aria-label")).toBe(t.home.retry);
        click(btn);
        await flush();
        const items = [...row.querySelectorAll(".retry-item")];
        const retryAs = (eng: string) =>
            t.home.retryAs.replace("{engine}", eng);
        expect(items.map((x) => x.textContent)).toEqual([
            t.home.retry,
            retryAs(t.home.engineAuto),
            retryAs("hjfy-pdflatex"),
            retryAs("xelatex"),
        ]);
        click(items[0] as HTMLElement);
        await flush();
        expect(mocks.retry).toHaveBeenCalledWith("a3");
        expect(mocks.resetLive).toHaveBeenCalledWith("a3", { pin: false });
    });

    it("↻ 菜单引擎子项 → api.retry 带 options.engine（含 auto）", async () => {
        renderList();
        const row = [...root.querySelectorAll(".task-wrap")].find((w) =>
            w.textContent?.includes("fault gamma"),
        )!;
        click(row.querySelector(".task-act") as HTMLButtonElement);
        await flush();
        const items = [...row.querySelectorAll(".retry-item")];
        // xelatex → {options:{engine:"xelatex"}}
        click(items[3] as HTMLElement);
        await flush();
        expect(mocks.retry).toHaveBeenCalledWith("a3", {
            options: { engine: "xelatex" },
        });
        // 自动路由 → 显式发送 {options:{engine:"auto"}}，覆盖已存 engine_resolved
        mocks.retry.mockClear();
        click(row.querySelector(".task-act") as HTMLButtonElement);
        await flush();
        click(row.querySelectorAll(".retry-item")[1] as HTMLElement);
        await flush();
        expect(mocks.retry).toHaveBeenCalledWith("a3", {
            options: { engine: "auto" },
        });
    });

    it("needs_auth 行在本地跳 #/settings，在 serverMode 跳 #/reader/:id", async () => {
        renderList();
        const row = () =>
            [...root.querySelectorAll(".task-wrap")].find((w) =>
                w.textContent?.includes("auth delta"),
            )!;
        const link = () =>
            row().querySelector("a.task-act") as HTMLAnchorElement;
        expect(link().getAttribute("href")).toBe("#/settings");
        expect(row().querySelector("button.task-act")).toBeNull();

        dispose?.();
        vi.spyOn(settingsStore, "serverMode").mockReturnValue(true);
        renderList();
        await flush();
        expect(link().getAttribute("href")).toBe("#/reader/a4");
    });

    it("删除失败时全局 toast 报错并包含任务标题", async () => {
        mocks.remove.mockRejectedValueOnce(new Error("boom"));
        renderList();
        const row = [...root.querySelectorAll(".task-wrap")].find((w) =>
            w.textContent?.includes("done beta"),
        )!;
        click(row.querySelector(".task-del") as HTMLButtonElement);
        await flush();
        click(
            document.body.querySelector(
                "dialog.tx-dialog .tx-confirm-foot .btn-primary",
            )!,
        );
        await flush();
        expect(toast.toasts()).toHaveLength(1);
        expect(toast.toasts()[0]?.kind).toBe("err");
        expect(toast.toasts()[0]?.text).toBe(
            colonJoin(t.home.delFailed, "done beta"),
        );
    });

    it("done 行无快捷臂（只有下载/删除）", () => {
        renderList();
        const row = [...root.querySelectorAll(".task-wrap")].find((w) =>
            w.textContent?.includes("done beta"),
        )!;
        expect(row.querySelector(".task-act")).toBeNull();
        expect(row.querySelector(".task-dlt")).not.toBeNull();
        expect(row.querySelector(".task-del")).not.toBeNull();
    });
});

describe("U5：清理菜单 + 删除确认框", () => {
    const openMenu = async () => {
        click(root.querySelector(".task-clean") as HTMLElement);
        await flush();
    };

    it("开菜单即 dry-run 预估，菜单项内联可释放量", async () => {
        renderList();
        await openMenu();
        expect(mocks.slimTasks).toHaveBeenCalledWith({ dry: true });
        expect(root.querySelector(".maint-slim .menu-hint")?.textContent).toBe(
            t.home.maintSlimEst.replace("{size}", "1.4 MB"),
        );
        expect(root.querySelector(".maint-purge .menu-hint")?.textContent).toBe(
            t.home.purgeN.replace("{n}", "4"),
        );
    });

    it("「清理中间文件」实跑 POST /tasks/slim 并回显释放量", async () => {
        renderList();
        await openMenu();
        mocks.slimTasks.mockClear();
        click(root.querySelector(".maint-slim") as HTMLElement);
        await flush();
        expect(mocks.slimTasks).toHaveBeenCalledTimes(1);
        expect(mocks.slimTasks.mock.calls[0]?.[0]?.dry).toBeFalsy();
        expect(mocks.remove).not.toHaveBeenCalled();
        expect(toast.toasts().at(-1)?.kind).toBe("ok");
        expect(toast.toasts().at(-1)?.text).toBe(
            t.home.slimFreed.replace("{size}", "1.4 MB"),
        );
    });

    it("freed_bytes=0 时回显无可清", async () => {
        renderList();
        await openMenu();
        mocks.slimTasks.mockClear();
        mocks.slimTasks.mockResolvedValue({ slimmed: 0, freed_bytes: 0 });
        click(root.querySelector(".maint-slim") as HTMLElement);
        await flush();
        expect(toast.toasts().at(-1)?.kind).toBe("ok");
        expect(toast.toasts().at(-1)?.text).toBe(t.home.slimNone);
    });

    it("「删除已结束」出确认框，确认后删全部终态行", async () => {
        renderList();
        await openMenu();
        click(root.querySelector(".maint-purge") as HTMLElement);
        await flush();
        expect(document.body.querySelector(".purge-box")).not.toBeNull();
        expect(root.querySelector(".maint-menu")).toBeNull();
        click(document.body.querySelector(".purge-confirm") as HTMLElement);
        await flush();
        // a2/a5 done + a3 fault + a4 needs_auth——终态全口径
        expect(mocks.remove.mock.calls.map((c) => c[0]).sort()).toEqual([
            "a2",
            "a3",
            "a4",
            "a5",
        ]);
        expect(document.body.querySelector(".purge-box")).toBeNull();
        expect(toast.toasts().at(-1)?.kind).toBe("ok");
        expect(toast.toasts().at(-1)?.text).toBe(
            t.home.purgeDone.replace("{n}", "4"),
        );
    });

    it("确认框取消勾选「已完成」→ 只删未完成", async () => {
        renderList();
        await openMenu();
        click(root.querySelector(".maint-purge") as HTMLElement);
        await flush();
        const cb = document.body.querySelector(
            ".purge-opt input",
        ) as HTMLInputElement;
        cb.checked = false;
        cb.dispatchEvent(new Event("change", { bubbles: true }));
        await flush();
        expect(
            (document.body.querySelector(".purge-confirm") as HTMLButtonElement)
                .textContent,
        ).toBe(t.home.purgeDo.replace("{n}", "2"));
        click(document.body.querySelector(".purge-confirm") as HTMLElement);
        await flush();
        expect(mocks.remove.mock.calls.map((c) => c[0]).sort()).toEqual([
            "a3",
            "a4",
        ]);
    });

    it("确认框取消钮关框不删", async () => {
        renderList();
        await openMenu();
        click(root.querySelector(".maint-purge") as HTMLElement);
        await flush();
        click(document.body.querySelector(".purge-cancel") as HTMLElement);
        await flush();
        expect(document.body.querySelector(".purge-box")).toBeNull();
        expect(mocks.remove).not.toHaveBeenCalled();
    });

    it("无终态行时 purge 菜单项 disabled", async () => {
        renderList([snap("b1", { status: "translating", progress: 10 })]);
        await openMenu();
        expect(
            (root.querySelector(".maint-purge") as HTMLButtonElement).disabled,
        ).toBe(true);
    });
});

describe("论文库交付与查找", () => {
    const chip = (label: string) =>
        [...root.querySelectorAll(".task-chip")].find((el) =>
            el.textContent?.startsWith(label),
        )!;
    const search = (value: string) => {
        const input = root.querySelector<HTMLInputElement>(".task-search")!;
        input.value = value;
        input.dispatchEvent(new Event("input", { bubbles: true }));
    };
    it("同一 arXiv 的可读译本收进单行，菜单展示 v* 译本并支持删除和另译", async () => {
        const paper = { title: "One", arxiv_id: "2609.20807v1" };
        renderList([
            snap("a", {
                ...paper,
                model: "deepseek-v4.1-flash",
                published_engine: "hjfy-pdflatex",
                target_lang: "zh-CN",
                created_at: 1700000000,
                last_read_at: 999,
            }),
            snap("b", {
                ...paper,
                kind: "arxiv_html",
                arxiv_id: "2609.20807v2",
                model: "hy-mt3-1.8b",
                published_engine: "html",
                status: "partial",
                readable: true,
                created_at: 1800000000,
            }),
            snap("c", { ...paper, status: "translating" }),
            snap("d", { title: "One", arxiv_id: "2609.20808" }),
            snap("e", { title: "One", source_name: "One.tex" }),
        ]);
        // 5 条任务中 a/b 同论文合并为 1 行，总共 4 行
        expect(root.querySelectorAll(".edition-group")).toHaveLength(0);
        expect(root.querySelectorAll(".task-wrap")).toHaveLength(4);
        expect(root.querySelectorAll(".task-read")).toHaveLength(0);
        expect(root.querySelectorAll(".task-time")).toHaveLength(0);
        expect(root.querySelectorAll(".task-time-m")).toHaveLength(0);
        // 主行优先最近读过的可读译本 a
        const groupedRow = [...root.querySelectorAll(".task-wrap")].find((w) =>
            w.querySelector(".task-editions-btn"),
        )!;
        expect(
            groupedRow.querySelector("a.task-row")?.getAttribute("href"),
        ).toBe("#/reader/a");
        expect(groupedRow.querySelector(".task-id")?.textContent).toBe(
            "2609.20807",
        );
        expect(groupedRow.querySelector(".task-model")).toBeNull();
        expect(groupedRow.querySelector(".task-partial")).toBeNull();
        expect(groupedRow.querySelector(".task-kind")).toBeNull();
        expect(groupedRow.querySelector(".task-engine")).toBeNull();
        expect(groupedRow.querySelector(".task-lang")).toBeNull();
        expect(groupedRow.querySelector(".task-another")).toBeNull();

        click(chip(t.home.fActive));
        expect(rows().map((row) => row.getAttribute("href"))).toEqual([
            "#/reader/c",
        ]);
        click(chip(t.home.multiple));
        search("flash");
        expect(rows()).toHaveLength(1);
        expect(rows()[0].getAttribute("href")).toBe("#/reader/a");

        // 展开多译本菜单：按创建新→旧展示 v2 HTML 部分译文 与 v1 deepseek
        click(root.querySelector(".task-editions-btn")!);
        await flush();
        const menuLinks = [
            ...root.querySelectorAll<HTMLAnchorElement>(".edition-menu-link"),
        ];
        expect(menuLinks.map((a) => a.getAttribute("href"))).toEqual([
            "#/reader/b",
            "#/reader/a",
        ]);
        expect(menuLinks[0].textContent).toContain("v2 · hy-mt3-1.8b · HTML");
        expect(menuLinks[0].textContent).toContain(t.home.partialRead);
        expect(menuLinks[1].textContent).toContain("v1 · deepseek-v4.1-flash");
        expect(menuLinks[1].getAttribute("aria-current")).toBe("true");
        expect(
            root.querySelector(".edition-menu-fresh")?.getAttribute("href"),
        ).toBe("#/arxiv/2609.20807");

        // 菜单内删除指定译本 b
        const delBtns = [
            ...root.querySelectorAll<HTMLButtonElement>(".edition-menu-del"),
        ];
        click(delBtns[0]);
        await flush();
        click(
            document.body.querySelector(
                "dialog.tx-dialog .tx-confirm-foot .btn-primary",
            )!,
        );
        await flush();
        expect(mocks.remove).toHaveBeenCalledWith("b");

        click(chip(t.home.fDone));
        expect(titles()).toEqual(["One"]);
        expect(rows()[0].getAttribute("href")).toBe("#/reader/a");
        search("missing");
        expect(rows()).toHaveLength(0);
        expect(root.querySelector(".task-empty-cta")).toBeNull();
    });

    it("空搜索命中合法 arXiv ID 时显示跳转翻译页的快捷链接", async () => {
        renderList(seed);
        search("https://arxiv.org/abs/2612.04545v2");
        await flush();
        expect(rows()).toHaveLength(0);
        const cta = root.querySelector<HTMLAnchorElement>(".task-empty-cta");
        expect(cta).not.toBeNull();
        expect(cta?.getAttribute("href")).toBe("#/arxiv/2612.04545v2");
        expect(cta?.textContent).toBe(
            t.home.translateArxiv.replace("{id}", "2612.04545v2"),
        );

        // 列表本身为空时输入合法 ID 也展示快捷翻译入口
        dispose?.();
        resetTaskListUiState();
        renderList([]);
        search("2612.04545");
        await flush();
        const emptyCta =
            root.querySelector<HTMLAnchorElement>(".task-empty-cta");
        expect(emptyCta?.getAttribute("href")).toBe("#/arxiv/2612.04545");
    });

    it("可读 arXiv 论文主行仅保留标题与基础编号，非可读或非 arXiv 任务保留状态与详情", () => {
        renderList([
            snap("def", {
                title: "Default",
                arxiv_id: "2609.00001v1",
                model: "deepseek-v4.1-flash",
                published_engine: "hjfy-pdflatex",
                target_lang: "zh-CN",
            }),
            snap("xe", {
                title: "XeLaTeX",
                arxiv_id: "2609.00002v1",
                model: "hy-mt3-1.8b",
                published_engine: "xelatex",
                target_lang: "en",
                status: "partial",
                readable: true,
            }),
            snap("html", {
                title: "HtmlPaper",
                kind: "arxiv_html",
                arxiv_id: "2609.00003v2",
                model: "hy-mt3-1.8b",
                published_engine: "html",
            }),
            snap("fail", {
                title: "FailedPaper",
                arxiv_id: "2609.00004v2",
                model: "deepseek-v4.1-flash",
                published_engine: "xelatex",
                target_lang: "en",
                status: "fault",
                readable: false,
                error: { code: "compile", message: "boom" },
            }),
        ]);
        const wrapOf = (title: string) =>
            [...root.querySelectorAll(".task-wrap")].find(
                (w) => w.querySelector(".task-title")?.textContent === title,
            )!;
        for (const [title, baseId] of [
            ["Default", "2609.00001"],
            ["XeLaTeX", "2609.00002"],
            ["HtmlPaper", "2609.00003"],
        ]) {
            const w = wrapOf(title);
            expect(w.querySelector(".task-id")?.textContent).toBe(baseId);
            expect(w.querySelector(".task-engine")).toBeNull();
            expect(w.querySelector(".task-lang")).toBeNull();
            expect(w.querySelector(".task-kind")).toBeNull();
            expect(w.querySelector(".task-model")).toBeNull();
            expect(w.querySelector(".task-partial")).toBeNull();
        }
        const failed = wrapOf("FailedPaper");
        expect(failed.querySelector(".task-status")?.textContent).toBe(
            t.status.fault,
        );
        expect(failed.querySelector(".task-id")?.textContent).toBe(
            "2609.00004v2",
        );
        expect(failed.querySelector(".task-model")?.textContent).toBe(
            "deepseek-v4.1-flash",
        );
        expect(failed.querySelector(".task-engine")?.textContent).toBe(
            "xelatex",
        );
        expect(failed.querySelector(".task-lang")?.textContent).toBe("en");
        expect(failed.querySelector(".task-err")?.textContent).toBe(
            "[compile]",
        );
    });
    it("primaryEdition 排序优先级：last_read_at > done > 更高 v* > created_at", () => {
        const unreadUnverOld = snap("unver-old", {
            arxiv_id: "2612.41057",
            status: "done",
            readable: true,
            created_at: 100,
        });
        const unreadV1DoneNew = snap("v1-done-new", {
            arxiv_id: "2612.41057v1",
            status: "done",
            readable: true,
            created_at: 300,
        });
        const unreadV2DoneOld = snap("v2-done-old", {
            arxiv_id: "2612.41057v2",
            status: "done",
            readable: true,
            created_at: 200,
        });
        const unreadV10DoneOld = snap("v10-done-old", {
            arxiv_id: "2612.41057v10",
            status: "done",
            readable: true,
            created_at: 150,
        });
        const unreadV10DoneNew = snap("v10-done-new", {
            arxiv_id: "2612.41057v10",
            status: "done",
            readable: true,
            created_at: 400,
        });
        const unreadV99PartialNew = snap("v99-partial", {
            arxiv_id: "2612.41057v99",
            status: "partial",
            readable: true,
            created_at: 999,
        });
        const readOlder = snap("read-older", {
            arxiv_id: "2612.41057v1",
            status: "partial",
            readable: true,
            last_read_at: 100,
            created_at: 50,
        });
        const readNewer = snap("read-newer", {
            arxiv_id: "2612.41057",
            status: "partial",
            readable: true,
            last_read_at: 200,
            created_at: 10,
        });
        const nonReadableRead = snap("unreadable", {
            arxiv_id: "2612.41057v99",
            status: "fault",
            readable: false,
            last_read_at: 9999,
            created_at: 9999,
        });

        // 1) last_read_at 最高者胜（忽略不可读项的 last_read_at）
        expect(
            primaryEdition([
                nonReadableRead,
                unreadV10DoneNew,
                readOlder,
                readNewer,
            ]).task_id,
        ).toBe("read-newer");
        expect(primaryEdition([unreadV10DoneNew, readOlder]).task_id).toBe(
            "read-older",
        );
        // 2) done 优于 partial（即使 partial 版本更高、创建更新）
        expect(
            primaryEdition([unreadV99PartialNew, unreadUnverOld]).task_id,
        ).toBe("unver-old");
        // 3) 更高 arXiv 版本号（v10 > v2 > v1 > 无版本）
        expect(primaryEdition([unreadUnverOld, unreadV1DoneNew]).task_id).toBe(
            "v1-done-new",
        );
        expect(primaryEdition([unreadV1DoneNew, unreadV2DoneOld]).task_id).toBe(
            "v2-done-old",
        );
        expect(
            primaryEdition([unreadV2DoneOld, unreadV10DoneOld]).task_id,
        ).toBe("v10-done-old");
        // 4) 同优先级同版本取最新 created_at
        expect(
            primaryEdition([unreadV10DoneOld, unreadV10DoneNew]).task_id,
        ).toBe("v10-done-new");
    });
    it("按译文是否存在筛选，并按上次阅读时间排序", () => {
        renderList([
            snap("one", {
                status: "partial",
                title: "One",
                readable: true,
                last_read_at: 400,
            }),
            snap("two", { status: "partial", title: "Two", readable: false }),
            snap("three", {
                title: "Three",
                readable: true,
                last_read_at: 500,
            }),
        ]);
        click(chip(t.home.fDone));
        expect(titles()).toEqual(["One", "Three"]);
        expect(root.querySelector(".task-partial")?.textContent).toBe(
            t.home.partialRead,
        );
        expect(root.querySelector(".task-bar")).toBeNull();
        click(chip(t.home.fRecent));
        expect(titles()).toEqual(["Three", "One"]);
        click(chip(t.home.fFailed));
        expect(titles()).toEqual(["Two"]);
    });
    it("支持组合关键词、链接、版本号，限制每次增加的行数", () => {
        renderList(
            Array.from({ length: 120 }, (_, i) =>
                snap("paper" + i, {
                    model: "deepseek-v4.1-flash",
                    title: "My test " + i,
                    arxiv_id: "2607." + String(i).padStart(5, "0") + "v2",
                }),
            ),
        );
        expect(rows()).toHaveLength(100);
        click(root.querySelector(".library-more")!);
        expect(rows()).toHaveLength(120);
        search("test 0");
        expect(titles()).toEqual(["My test 0"]);
        search("flash TEST 00112");
        expect(titles()).toEqual(["My test 112"]);
        search("https://arxiv.org/pdf/2607.00112v2.pdf");
        expect(titles()).toEqual(["My test 112"]);
        search("");
        expect(rows()).toHaveLength(100);
    });
    it("批量操作只应用到已显示且已结束的行", async () => {
        renderList();
        search("epsilon");
        click(root.querySelector(".task-clean")!);
        click(root.querySelector(".maint-purge")!);
        click(document.body.querySelector(".purge-confirm")!);
        await flush();
        expect(mocks.remove).toHaveBeenCalledTimes(1);
        expect(mocks.remove).toHaveBeenCalledWith("a5");
    });

    it("运行中任务排在较晚提交的排队任务之前，且非终态状态不重复展示", () => {
        renderList([
            snap("q1", {
                title: "Queued Later",
                status: "queued",
                created_at: 2_000,
                progress: 0,
            }),
            snap("r1", {
                title: "Running Earlier",
                status: "translating",
                stage: "translating",
                created_at: 1_000,
                progress: 65,
            }),
        ]);
        expect(titles()).toEqual(["Running Earlier", "Queued Later"]);
        const runningRow = rows()[0];
        const label = t.status.translating;
        expect(runningRow.textContent?.split(label).length).toBe(2);
    });
});
