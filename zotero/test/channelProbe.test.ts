import { assert } from "chai";
import type {
  ChannelsViewResponse,
  ProbeReport,
  PublicChannel,
  Stage1ProbeResult,
} from "../src/contracts";
import { pickProbeTarget, summarizeProbe } from "../src/modules/prefs";

/**
 * Pure channel-probing helpers in prefs.ts: pickProbeTarget (4-tier fallback:
 * pinned route -> active_id -> first enabled -> first entry) and summarizeProbe
 * (ProbeReport -> { ok, label } verdict summary).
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

describe("prefs channel probe helpers", function () {
  describe("pickProbeTarget", function () {
    it("prefers explicitly pinned route channel", function () {
      const v = view([channel("a"), channel("b")], {
        channel_id: "a",
        model: "",
      });
      assert.equal(pickProbeTarget(v), "a");
    });

    it("falls back to active_id when route is auto", function () {
      const v = view([channel("a"), channel("b")], undefined, "b");
      assert.equal(pickProbeTarget(v), "b");
    });

    it("falls back to first enabled channel when active_id is empty", function () {
      const v = view([channel("a", { enabled: false }), channel("b")]);
      assert.equal(pickProbeTarget(v), "b");
    });

    it("falls back to first channel when all are disabled and none active", function () {
      const v = view([channel("a", { enabled: false })]);
      assert.equal(pickProbeTarget(v), "a");
    });

    it("returns empty string when channel list is empty", function () {
      assert.equal(pickProbeTarget(view([])), "");
    });
  });

  describe("summarizeProbe", function () {
    it("formats usable models with latencies using zh-CN punctuation", function () {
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

    it("returns ok=false with stage1 token on auth_failed", function () {
      const s = summarizeProbe(report("auth_failed"), "zh-CN");
      assert.isFalse(s.ok);
      assert.include(s.label, "stage1=auth_failed");
    });

    it("appends stage1 detail with zh-CN full-width colon", function () {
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

    it("returns ok=true with stage1 summary when no models are probed", function () {
      const s = summarizeProbe(report("ok"), "zh-CN");
      assert.isTrue(s.ok);
      assert.equal(s.label, "stage1=ok");
    });

    it("treats no_models_dir as healthy when models are usable", function () {
      const s = summarizeProbe(
        report("no_models_dir", { m1: { verdict: "usable" } }),
        "zh-CN",
      );
      assert.isTrue(s.ok);
      assert.equal(s.label, "m1");
    });

    it("returns ok=false with uid=verdict list when no models are usable", function () {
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

    it("collapses more than 3 usable models with +N suffix", function () {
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

    it("defaults missing stage1 to unreachable without throwing", function () {
      const s = summarizeProbe({} as ProbeReport, "zh-CN");
      assert.isFalse(s.ok);
      assert.include(s.label, "unreachable");
    });
  });
});
