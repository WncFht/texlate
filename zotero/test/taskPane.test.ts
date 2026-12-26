import { assert } from "chai";
import type { TaskSnapshot } from "../src/contracts";
import {
  createBatch,
  endLine,
  openLine,
  setPhase,
} from "../src/modules/progress";
import { registerTaskPane } from "../src/modules/taskPane";

interface FakeNode {
  tag: string;
  parentNode: FakeNode | null;
  children: FakeNode[];
  style: Record<string, string>;
  attrs: Record<string, string>;
  textContent: string;
  max?: number;
  value?: number;
  readonly firstChild: FakeNode | null;
  readonly nextSibling: FakeNode | null;
  append(...nodes: FakeNode[]): void;
  appendChild(node: FakeNode): FakeNode;
  insertBefore(node: FakeNode, ref: FakeNode | null): FakeNode;
  remove(): void;
  removeAttribute(name: string): void;
  replaceChildren(): void;
}

function makeFakeNode(tag: string, onReplaceChildren?: () => void): FakeNode {
  const node: FakeNode = {
    tag,
    parentNode: null,
    children: [],
    style: {},
    attrs: {},
    textContent: "",
    get firstChild() {
      return this.children[0] ?? null;
    },
    get nextSibling() {
      if (!this.parentNode) return null;
      const idx = this.parentNode.children.indexOf(this);
      return idx >= 0 ? (this.parentNode.children[idx + 1] ?? null) : null;
    },
    append(...nodes: FakeNode[]) {
      for (const n of nodes) this.appendChild(n);
    },
    appendChild(child: FakeNode) {
      return this.insertBefore(child, null);
    },
    insertBefore(child: FakeNode, ref: FakeNode | null) {
      if (child.parentNode) {
        const oldIdx = child.parentNode.children.indexOf(child);
        if (oldIdx >= 0) child.parentNode.children.splice(oldIdx, 1);
      }
      child.parentNode = this;
      if (ref == null) {
        this.children.push(child);
      } else {
        const idx = this.children.indexOf(ref);
        if (idx >= 0) this.children.splice(idx, 0, child);
        else this.children.push(child);
      }
      return child;
    },
    remove() {
      if (!this.parentNode) return;
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) this.parentNode.children.splice(idx, 1);
      this.parentNode = null;
    },
    removeAttribute(name: string) {
      delete this.attrs[name];
      if (name === "value") delete this.value;
    },
    replaceChildren() {
      onReplaceChildren?.();
      for (const c of this.children) c.parentNode = null;
      this.children = [];
    },
  };
  return node;
}

describe("taskPane in-place DOM patching", function () {
  const g = globalThis as unknown as Record<string, unknown>;
  let origItemPaneManager: unknown;
  let origAddon: unknown;
  let origZtoolkit: unknown;

  beforeEach(function () {
    const z = Zotero as unknown as Record<string, unknown>;
    origItemPaneManager = z.ItemPaneManager;
    origAddon = g.addon;
    origZtoolkit = g.ztoolkit;
  });

  afterEach(function () {
    const z = Zotero as unknown as Record<string, unknown>;
    z.ItemPaneManager = origItemPaneManager;
    g.addon = origAddon;
    g.ztoolkit = origZtoolkit;
  });

  it("patches task rows in-place without replaceChildren, shows done/total chunks and engine badge", function () {
    let replaceCalls = 0;
    const body = makeFakeNode("div", () => {
      replaceCalls += 1;
    });
    const doc = {
      createElementNS: (_ns: string, tag: string) => makeFakeNode(tag),
    } as unknown as Document;

    interface RegisteredSection {
      onInit: (ctx: {
        doc: Document;
        body: HTMLDivElement;
        setEnabled: (on: boolean) => void;
        setSectionSummary: (s: string) => void;
      }) => void;
      onDestroy: (ctx: { body: HTMLDivElement }) => void;
    }
    const captured: { opts: RegisteredSection | null } = { opts: null };

    const z = Zotero as unknown as Record<string, unknown>;
    z.ItemPaneManager = {
      registerSection: (opts: RegisteredSection) => {
        captured.opts = opts;
      },
    };
    g.ztoolkit = {
      log: () => {},
      ProgressWindow: class {
        createLine() {}
        show() {}
      },
    };
    g.addon = {
      data: {
        locale: {
          current: {
            formatMessagesSync: (msgs: Array<{ id: string }>) =>
              msgs.map((m) => ({
                value:
                  m.id === "texlate-phase-translating"
                    ? "Translating"
                    : m.id === "texlate-taskpane-empty"
                      ? "No tasks"
                      : m.id,
              })),
          },
        },
      },
    };

    registerTaskPane();
    assert.isNotNull(captured.opts);
    const section = captured.opts!;
    const summaries: string[] = [];
    section.onInit({
      doc,
      body: body as unknown as HTMLDivElement,
      setEnabled: () => {},
      setSectionSummary: (s) => summaries.push(s),
    });

    try {
      const batch = createBatch();
      const line = openLine(batch, 9001, "Paper A");
      assert.strictEqual(body.children.length, 1);
      const rowBefore = body.children[0];

      // Simulate translating poll updates with chunk counters.
      setPhase(line, {
        task_id: "t_1",
        kind: "arxiv",
        status: "translating",
        stage: "translating",
        progress: 42,
        message: "",
        counters: { done: 15, total: 36 },
        error: null,
        artifacts: {},
        warnings: [],
        published_rev: 0,
        last_seq: 1,
        created_at: 0,
        updated_at: 0,
      } as TaskSnapshot);

      // Exact same row DOM node is preserved in-place; replaceChildren never called.
      assert.strictEqual(body.children[0], rowBefore);
      assert.strictEqual(replaceCalls, 0);
      const statusRow = rowBefore.children[1];
      assert.strictEqual(
        statusRow.children[0].textContent,
        "Translating 42% (15/36)",
      );
      const progressBar = rowBefore.children[2];
      assert.strictEqual(progressBar.tag, "progress");
      assert.strictEqual(progressBar.value, 42);

      // Completion patches the same row, removes progress bar, and shows engine badge.
      endLine(line, "success", "Done", "hjfy-pdflatex");
      assert.strictEqual(body.children[0], rowBefore);
      assert.strictEqual(replaceCalls, 0);
      assert.strictEqual(rowBefore.children.length, 2);
      assert.strictEqual(statusRow.children[0].textContent, "✓ Done");
      assert.strictEqual(statusRow.children[1].textContent, "hjfy-pdflatex");
    } finally {
      section.onDestroy({ body: body as unknown as HTMLDivElement });
    }
  });
});
