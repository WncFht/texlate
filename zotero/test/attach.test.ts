import { assert } from "chai";
import {
  attachTitle,
  getTexlateMark,
  kindLabel,
  setTexlateMark,
} from "../src/modules/attach";

/**
 * Item stub covering the mark seam: getField/setField over a field map +
 * a no-op saveTx (mark reads/writes touch nothing else on the item).
 */
function item(fields: Record<string, string>): Zotero.Item {
  return {
    getField: (name: string) => fields[name] ?? "",
    setField: (name: string, v: string) => {
      fields[name] = v;
    },
    saveTx: async () => {},
  } as unknown as Zotero.Item;
}

describe("attach marks", function () {
  describe("getTexlateMark", function () {
    it("parses the `texlate: t_*` line", function () {
      assert.strictEqual(
        getTexlateMark(item({ extra: "texlate: t_abc123" })),
        "t_abc123",
      );
    });

    it("tolerates full-width colon and mark mid-field", function () {
      assert.strictEqual(
        getTexlateMark(item({ extra: "PMID: 1\ntexlate：t_x9\nother" })),
        "t_x9",
      );
    });

    it("returns null for absent or non-task-id marks", function () {
      assert.isNull(getTexlateMark(item({})));
      assert.isNull(getTexlateMark(item({ extra: "no mark here" })));
      // mark value must be a task id (t_[a-z0-9]+)
      assert.isNull(getTexlateMark(item({ extra: "texlate: not-a-task" })));
    });
  });

  describe("setTexlateMark", function () {
    it("writes the mark into an empty extra", async function () {
      const it_ = item({});
      await setTexlateMark(it_, "t_new1");
      assert.strictEqual(getTexlateMark(it_), "t_new1");
    });

    it("appends after existing lines, keeping them byte-for-byte", async function () {
      const it_ = item({ extra: "PMID: 42\nsome note" });
      await setTexlateMark(it_, "t_new2");
      assert.strictEqual(
        it_.getField("extra" as _ZoteroTypes.Item.ItemField),
        "PMID: 42\nsome note\ntexlate: t_new2",
      );
    });

    it("replaces an existing mark line in place", async function () {
      const it_ = item({ extra: "before\ntexlate: t_old\nafter" });
      await setTexlateMark(it_, "t_new3");
      assert.strictEqual(
        it_.getField("extra" as _ZoteroTypes.Item.ItemField),
        "before\ntexlate: t_new3\nafter",
      );
    });

    it("inserts before a trailing empty line", async function () {
      const it_ = item({ extra: "tail\n" });
      await setTexlateMark(it_, "t_new4");
      assert.strictEqual(
        it_.getField("extra" as _ZoteroTypes.Item.ItemField),
        "tail\ntexlate: t_new4\n",
      );
    });

    it("preserves unrelated user `texlate:` Extra notes instead of clobbering them", async function () {
      const it_ = item({ extra: "texlate: my personal reading note\nPMID: 7" });
      await setTexlateMark(it_, "t_new5");
      assert.strictEqual(
        it_.getField("extra" as _ZoteroTypes.Item.ItemField),
        "texlate: my personal reading note\nPMID: 7\ntexlate: t_new5",
      );
      assert.strictEqual(getTexlateMark(it_), "t_new5");
    });
  });

  describe("localized attachment titles", function () {
    const g = globalThis as unknown as Record<string, unknown>;
    let origAddon: unknown;

    beforeEach(function () {
      origAddon = g.addon;
    });

    afterEach(function () {
      g.addon = origAddon;
    });

    function mockLocale(map: Record<string, string>) {
      g.addon = {
        data: {
          locale: {
            current: {
              formatMessagesSync: (msgs: Array<{ id: string }>) =>
                msgs.map((m) => ({ value: map[m.id] ?? null })),
            },
          },
        },
      };
    }

    it("uses Fluent labels in en-US and zh-CN and falls back to raw kind", function () {
      const it_ = item({ title: "Attention Is All You Need" });

      mockLocale({
        "texlate-attach-kind-zh-pdf": "Chinese",
        "texlate-attach-kind-en-pdf": "English Original",
      });
      assert.strictEqual(kindLabel("zh.pdf"), "Chinese");
      assert.strictEqual(kindLabel("en.pdf"), "English Original");
      assert.strictEqual(
        attachTitle(it_, "zh.pdf"),
        "TeXlate Chinese - Attention Is All You Need",
      );
      assert.strictEqual(
        attachTitle(it_, "en.pdf"),
        "TeXlate English Original - Attention Is All You Need",
      );

      mockLocale({
        "texlate-attach-kind-zh-pdf": "中文",
        "texlate-attach-kind-en-pdf": "英文原文",
      });
      assert.strictEqual(
        attachTitle(it_, "zh.pdf"),
        "TeXlate 中文 - Attention Is All You Need",
      );
      assert.strictEqual(
        attachTitle(it_, "en.pdf"),
        "TeXlate 英文原文 - Attention Is All You Need",
      );
      assert.strictEqual(
        attachTitle(it_, "dual.pdf"),
        "TeXlate dual.pdf - Attention Is All You Need",
      );
    });
  });
});
