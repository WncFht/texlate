import { assert } from "chai";
import type {
  ChannelsViewResponse,
  ProbeReport,
  PublicChannel,
  Stage1ProbeResult,
} from "../src/contracts";
import { pickProbeTarget, summarizeProbe } from "../src/modules/prefs";

/**
 * prefs.ts 渠道探针纯函数面：pickProbeTarget（目标 id 四级回退：
 * 路由钉死 → active_id → 首个启用 → 表头）与 summarizeProbe
 * （报告 → { ok, label } verdict 令牌摘要）。
 * 纯函数不进 Zotero HTTP 面——checkChannel 的请求/状态行是它的薄壳。
 */

function channel(id: string, over: Partial<PublicChannel> = {}): PublicChannel {
  return {
    id,
    name: "",
    preset: "custom",
    base_url: `https://${id}.test/api`,
    protocol: "auto",
    models: [
      { model: "m1", redirect_model: "", enabled: true, max_concurrency: null },
    ],
    priority: 0,
    max_concurrency: null,
    enabled: true,
    has_api_key: true,
    key_env: "",
    has_env_key: false,
    ...over,
  };
}

function view(
  channels: PublicChannel[],
  route: { channel_id: string; model: string } = {
    channel_id: "auto",
    model: "",
  },
  active_id = "",
): ChannelsViewResponse {
  return { channels, route, active_id, active_model: "", cooling: [] };
}

function report(
  stage1: Stage1ProbeResult["verdict"],
  models: ProbeReport["models"] = {},
): ProbeReport {
  return {
    at: "2026-01-01T00:00:00Z",
    stage1: { verdict: stage1, models: [], detail: "" },
    models,
  };
}

describe("prefs 渠道探针纯函数", function () {
  describe("pickProbeTarget", function () {
    it("路由钉死渠道优先（测用户实际生效渠道）", function () {
      const v = view([channel("a"), channel("b")], {
        channel_id: "a",
        model: "",
      });
      assert.equal(pickProbeTarget(v), "a");
    });

    it("route auto → active_id 优先", function () {
      const v = view([channel("a"), channel("b")], undefined, "b");
      assert.equal(pickProbeTarget(v), "b");
    });

    it("无活动命中 → 首个启用条目", function () {
      const v = view([channel("a", { enabled: false }), channel("b")]);
      assert.equal(pickProbeTarget(v), "b");
    });

    it("全停用且无活动 → 表头兜底（disabled 的活动行仍是活动）", function () {
      const v = view([channel("a", { enabled: false })]);
      assert.equal(pickProbeTarget(v), "a");
    });

    it("空表 → 空串", function () {
      assert.equal(pickProbeTarget(view([])), "");
    });
  });

  describe("summarizeProbe", function () {
    it("stage1 ok + 全 usable → ok + 模型·延迟行（zh-CN 顿号）", function () {
      const s = summarizeProbe(
        report("ok", {
          "m-a": { verdict: "usable", latency_s: 0.4 },
          "m-b": { verdict: "usable", latency_s: 1.2 },
        }),
        "zh-CN",
      );
      assert.isTrue(s.ok);
      assert.equal(s.label, "m-a 0.4s、m-b 1.2s");
    });

    it("non-zh locale uses ASCII colon and comma punctuation", function () {
      const okRes = summarizeProbe(
        report("ok", {
          "m-a": { verdict: "usable", latency_s: 0 },
          "m-b": { verdict: "usable", latency_s: 1.2 },
        }),
        "en-US",
      );
      assert.isTrue(okRes.ok);
      assert.equal(okRes.label, "m-a 0s, m-b 1.2s");

      const errRes = summarizeProbe(
        {
          at: "",
          stage1: { verdict: "http_error", models: [], detail: "HTTP 502" },
          models: {},
        },
        "en-US",
      );
      assert.isFalse(errRes.ok);
      assert.equal(errRes.label, "stage1=http_error: HTTP 502");
    });

    it("stage1 auth_failed → not ok + stage1 令牌", function () {
      const s = summarizeProbe(report("auth_failed"), "zh-CN");
      assert.isFalse(s.ok);
      assert.include(s.label, "stage1=auth_failed");
    });

    it("stage1 带 detail → 摘要附 detail（zh-CN 全角冒号）", function () {
      const s = summarizeProbe(
        {
          at: "",
          stage1: { verdict: "http_error", models: [], detail: "HTTP 502" },
          models: {},
        },
        "zh-CN",
      );
      assert.isFalse(s.ok);
      assert.equal(s.label, "stage1=http_error：HTTP 502");
    });

    it("无模型行 + stage1 ok → ok（空渠道只到段1）", function () {
      const s = summarizeProbe(report("ok"), "zh-CN");
      assert.isTrue(s.ok);
      assert.equal(s.label, "stage1=ok");
    });

    it("no_models_dir 也当活渠道（异形端点无模型目录）", function () {
      const s = summarizeProbe(
        report("no_models_dir", { m1: { verdict: "usable" } }),
        "zh-CN",
      );
      assert.isTrue(s.ok);
      assert.equal(s.label, "m1");
    });

    it("stage1 ok 但模型全灭 → not ok + 逐 uid=verdict", function () {
      const s = summarizeProbe(
        report("ok", {
          "m-a": { verdict: "no_cjk" },
          "m-b": { verdict: "empty" },
        }),
        "zh-CN",
      );
      assert.isFalse(s.ok);
      assert.equal(s.label, "m-a=no_cjk m-b=empty");
    });

    it("usable 超 3 条折叠 +N", function () {
      const s = summarizeProbe(
        report("ok", {
          m1: { verdict: "usable" },
          m2: { verdict: "usable" },
          m3: { verdict: "usable" },
          m4: { verdict: "usable" },
          m5: { verdict: "usable" },
        }),
        "zh-CN",
      );
      assert.isTrue(s.ok);
      assert.equal(s.label, "m1、m2、m3、+2");
    });

    it("缺 stage1 键 → unreachable 兜底不炸", function () {
      const s = summarizeProbe({} as ProbeReport, "zh-CN");
      assert.isFalse(s.ok);
      assert.include(s.label, "unreachable");
    });
  });
});
