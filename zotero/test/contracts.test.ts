import { assert } from "chai";
import {
  ApiError,
  CancelledError,
  DB_TO_URL_KIND,
  isActiveStatus,
  isLocalHealth,
  isRetryableStatus,
  isTerminalStatus,
  NetworkError,
  TASK_STATUSES,
  TimeoutError,
} from "../src/contracts";

describe("contracts", function () {
  describe("status guards", function () {
    it("isActiveStatus accepts exactly the five active states", function () {
      for (const s of [
        "queued",
        "fetching",
        "parsing",
        "translating",
        "compiling",
      ]) {
        assert.isTrue(isActiveStatus(s), s);
      }
      for (const s of ["done", "fault", "", "COMPILING", "active"]) {
        assert.isFalse(isActiveStatus(s), s);
      }
    });

    it("isTerminalStatus accepts exactly the six terminal states", function () {
      for (const s of [
        "done",
        "partial",
        "fault",
        "cancelled",
        "interrupted",
        "needs_auth",
      ]) {
        assert.isTrue(isTerminalStatus(s), s);
      }
      for (const s of ["queued", "translating", "", "Done"]) {
        assert.isFalse(isTerminalStatus(s), s);
      }
    });

    it("isRetryableStatus = terminal minus done (server RETRYABLE_FROM)", function () {
      for (const s of [
        "fault",
        "partial",
        "cancelled",
        "interrupted",
        "needs_auth",
      ]) {
        assert.isTrue(isRetryableStatus(s), s);
      }
      for (const s of ["done", "queued", "translating", ""]) {
        assert.isFalse(isRetryableStatus(s), s);
      }
    });

    it("active and terminal sets are disjoint", function () {
      for (const s of [
        "queued",
        "fetching",
        "parsing",
        "translating",
        "compiling",
      ]) {
        assert.isFalse(isTerminalStatus(s), s);
      }
    });
  });

  describe("ApiError", function () {
    it("parses JSON {detail, code} bodies", function () {
      const e = new ApiError(
        400,
        '{"detail":"bad arxiv id","code":"invalid_arxiv_id"}',
      );
      assert.strictEqual(e.status, 400);
      assert.strictEqual(e.code, "invalid_arxiv_id");
      assert.strictEqual(e.detail, "bad arxiv id");
      assert.strictEqual(e.message, "HTTP 400: bad arxiv id");
      assert.strictEqual(e.name, "ApiError");
      assert.strictEqual(e.payload?.code, "invalid_arxiv_id");
    });

    it("parses the 409 {detail, code, task_id} shape", function () {
      const body = JSON.stringify({
        detail: "task already running",
        code: "conflict",
        task_id: "t_abc123",
      });
      const e = new ApiError(409, body);
      assert.strictEqual(e.status, 409);
      assert.strictEqual(e.code, "conflict");
      assert.strictEqual(e.detail, "task already running");
      assert.strictEqual(e.payload?.task_id, "t_abc123");
    });

    it("defaults code to http_error and detail to raw body when omitted", function () {
      const bare = new ApiError(502, "{}");
      assert.strictEqual(bare.code, "http_error");
      assert.strictEqual(bare.detail, "{}");

      const detailOnly = new ApiError(500, '{"detail":"kaput"}');
      assert.strictEqual(detailOnly.code, "http_error");
      assert.strictEqual(detailOnly.detail, "kaput");
    });

    it("keeps the raw body when it is not JSON", function () {
      const e = new ApiError(503, "service unavailable");
      assert.strictEqual(e.code, "http_error");
      assert.strictEqual(e.detail, "service unavailable");
      assert.strictEqual(e.message, "HTTP 503: service unavailable");
      assert.isUndefined(e.payload);
    });

    it("is an Error; NetworkError/TimeoutError/CancelledError carry their names", function () {
      assert.instanceOf(new ApiError(400, ""), Error);
      assert.strictEqual(new NetworkError("x").name, "NetworkError");
      assert.strictEqual(new TimeoutError("x").name, "TimeoutError");
      assert.strictEqual(new CancelledError().name, "CancelledError");
    });
  });

  describe("generated OpenAPI contracts", function () {
    it("re-exports DB_TO_URL_KIND and TASK_STATUSES from enums.gen", function () {
      assert.strictEqual(DB_TO_URL_KIND.zh_pdf, "zh.pdf");
      assert.strictEqual(DB_TO_URL_KIND.src_html, "src.html");
      assert.include(TASK_STATUSES, "needs_auth");
    });

    it("isLocalHealth discriminates LocalHealthResponse vs ServerHealthResponse", function () {
      assert.isTrue(
        isLocalHealth({
          ok: true,
          version: "1.0.0",
          commit: "abc",
          started_at: "2026-01-01T00:00:00Z",
          data_dir: "/tmp/texlate",
          mode: "local",
          platform: "linux",
          compilers: {
            babeldoc: false,
            "hjfy-pdflatex": true,
            xelatex: true,
            tex_packages: true,
          },
          env_override: {
            active: false,
            base_url: false,
            model: false,
            effective_model: "",
          },
          ready: { compiler: true, credential: false },
        }),
      );
      assert.isFalse(
        isLocalHealth({ ok: true, db: true, mode: "server", queue_depth: 0 }),
      );
    });
  });
});
