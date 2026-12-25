/**
 * flow.ts — production translate flow for one item (menu-triggered).
 *
 * translateItem NEVER throws: expected failures and unexpected exceptions are
 * both encoded in FlowResult.error as a STABLE MACHINE CODE (kebab-case,
 * optional ": detail" suffix — e.g. "server-unreachable", "task-fault: …").
 * Localized text goes to the item-pane task list (+ completion toast);
 * selftest/dev-verify match on the code prefix.
 */

import {
  ApiError,
  BootstrapError,
  CancelledError,
  NetworkError,
  TimeoutError,
  type AttachResult,
  type CancelSignal,
  type FileEntry,
  type FlowResult,
  type TaskSnapshot,
  type TerminalStatus,
  type TexlateClient,
  type TexlatePrefs,
} from "../contracts";
import { extractArxivId } from "./arxivId";
import { createClient } from "./client";
import { healthOrBootstrap } from "./bootstrap";
import { pollTask } from "./poller";
import { attachArtifacts, getTexlateMark, setTexlateMark } from "./attach";
import { loadPrefs } from "./prefs";
import {
  closeBatch,
  createBatch,
  endLine,
  openLine,
  setLineStatus,
  setPhase,
  shortTitle,
  type Batch,
  type ItemLine,
} from "./progress";
import { t } from "../utils/locale";
import {
  errText,
  fieldText,
  pluginSignal,
  sleep,
  throwIfAborted,
} from "../utils/misc";

/** Post-terminal retry window for /api/files visibility (design §二 竞态宽限). */
export const FILES_GRACE_MS = 20000;
export const FILES_GRACE_INTERVAL_MS = 2000;

const inflight = new Set<number>();

function fail(
  line: ItemLine,
  itemID: number,
  error: string,
  ftlKey: string,
  opts: {
    args?: Record<string, unknown>;
    taskId?: string;
    status?: TerminalStatus;
  } = {},
): FlowResult {
  endLine(line, "fail", t(ftlKey, opts.args));
  const { args: _a, ...rest } = opts;
  return { itemID, ok: false, error, ...rest };
}

/**
 * Terminal ≠ artifacts visible (server "done" races /api/files — pdf2zh
 * COMPLETED_FILE_GRACE_MS). Retry while the map is empty, or while zh_pdf is
 * absent despite zh.pdf being requested. Returns the last-seen map.
 */
export async function awaitFiles(
  client: TexlateClient,
  taskId: string,
  kinds: string[],
  signal: CancelSignal | undefined = pluginSignal(),
): Promise<Record<string, FileEntry>> {
  const needZh = kinds.includes("zh.pdf");
  const deadline = Date.now() + FILES_GRACE_MS;
  let artifacts: Record<string, FileEntry>;
  for (;;) {
    throwIfAborted(signal);
    try {
      artifacts = await client.listFiles(taskId);
    } catch {
      artifacts = {};
    }
    throwIfAborted(signal);
    // Match the FileEntry.url tail like attach.ts rather than spelling the
    // zh.pdf ↔ zh_pdf db-kind map a second way (server builds the url as
    // /api/files/{id}/{urlKind}).
    const hasZh = Object.values(artifacts).some((f) =>
      f.url.endsWith("/zh.pdf"),
    );
    const ok = Object.keys(artifacts).length > 0 && (!needZh || hasZh);
    if (ok || Date.now() >= deadline) return artifacts;
    await sleep(FILES_GRACE_INTERVAL_MS, signal);
  }
}

/** Terminal dispatch (design §二 状态映射). `snap.status` is terminal per pollTask. */
async function finish(
  line: ItemLine,
  item: Zotero.Item,
  client: TexlateClient,
  taskId: string,
  snap: TaskSnapshot,
  prefs: TexlatePrefs,
  signal?: CancelSignal,
): Promise<FlowResult> {
  const itemID = item.id;
  const status = snap.status as TerminalStatus;
  const at = { taskId, status };
  switch (status) {
    case "done":
    case "partial": {
      const artifacts = await awaitFiles(
        client,
        taskId,
        prefs.attachKinds,
        signal,
      );
      throwIfAborted(signal);
      const attach: AttachResult =
        Object.keys(artifacts).length === 0
          ? { attached: [], missing: [...prefs.attachKinds], failed: [] }
          : await attachArtifacts(item, client, taskId, {
              kinds: prefs.attachKinds,
              titleHint: fieldText(item, "title") || undefined,
            });
      // attached=0 is a failure only when something was actually wanted:
      // missing kinds or failed downloads. All-empty means every kind was
      // dedup-skipped (PDF already on the item) or nothing was requested.
      if (
        attach.attached.length === 0 &&
        (attach.missing.length > 0 || attach.failed.length > 0)
      ) {
        const reasons = [
          ...attach.missing.map((k) => `missing ${k}`),
          ...attach.failed.map((f) => `${f.kind}: ${f.reason}`),
        ].join("; ");
        return fail(
          line,
          itemID,
          `attach-failed: ${reasons}`,
          "flow-attach-failed",
          { args: { detail: reasons }, ...at },
        );
      }
      // Guard mark on attach.failed.length === 0 so partial attachment download
      // failures stay retryable instead of stranding the failed kind.
      if (attach.failed.length === 0 && getTexlateMark(item) !== taskId) {
        await setTexlateMark(item, taskId);
      }
      // Partial attach (≥1 attached, but some kinds missing/failed) still
      // succeeds — name the skipped kinds so e.g. a dead option isn't silent.
      const missed = [...attach.missing, ...attach.failed.map((f) => f.kind)];
      endLine(
        line,
        "success",
        missed.length > 0
          ? t("flow-done-missing", { kinds: missed.join(", ") })
          : status === "partial"
            ? t("flow-partial-warn")
            : t("flow-done"),
      );
      return { itemID, ok: true, status, taskId, attach };
    }
    case "fault": {
      const detail = snap.error?.message ?? snap.message;
      return fail(
        line,
        itemID,
        `task-fault: ${detail}`,
        "flow-error-task-fault",
        { args: { detail }, ...at },
      );
    }
    case "needs_auth": {
      try {
        Zotero.launchURL(`${prefs.serverUrl}/#/settings`);
      } catch {
        /* launch is best-effort */
      }
      return fail(line, itemID, "needs-auth", "flow-needs-auth", {
        args: { serverUrl: prefs.serverUrl },
        ...at,
      });
    }
    default:
      return fail(
        line,
        itemID,
        `task-${status}`,
        `flow-error-task-${status}`,
        at,
      );
  }
}

async function run(
  item: Zotero.Item,
  batch: Batch,
  signal?: CancelSignal,
): Promise<FlowResult> {
  const itemID = item.id;
  throwIfAborted(signal);
  const prefs = loadPrefs();
  const client = createClient(prefs);
  // Row opens before any check so early exits (untranslatable, already
  // translated, no arXiv id) still leave a visible row in the batch window.
  const title =
    shortTitle(fieldText(item, "title")) ||
    extractArxivId(item) ||
    `#${itemID}`;
  const line = openLine(batch, itemID, title);

  try {
    if (!item.isRegularItem()) {
      return fail(line, itemID, "not-regular-item", "flow-error-not-regular");
    }
  } catch {
    /* fall through — odd item still gets an arXiv-id shot */
  }
  const mark = getTexlateMark(item);
  if (mark) {
    endLine(line, "success", t("flow-already-translated"));
    return { itemID, ok: true, taskId: mark };
  }
  const arxivId = extractArxivId(item);
  if (!arxivId) {
    return fail(line, itemID, "no-arxiv-id", "flow-error-no-arxiv-id");
  }

  let taskId: string | undefined;
  try {
    const health = await healthOrBootstrap(
      client,
      prefs,
      (text) => setLineStatus(line, text),
      signal,
    );
    throwIfAborted(signal);
    if (!health.ok)
      return fail(
        line,
        itemID,
        "server-unhealthy",
        "flow-error-server-unhealthy",
      );
    const accepted = await client.createTask(arxivId);
    taskId = accepted.task_id;
    const snap = await pollTask(client, accepted.task_id, {
      intervalMs: prefs.pollIntervalMs,
      timeoutMs: prefs.pollTimeoutMs,
      onProgress: (s) => setPhase(line, s),
      signal,
    });
    return await finish(
      line,
      item,
      client,
      accepted.task_id,
      snap,
      prefs,
      signal,
    );
  } catch (e) {
    if (e instanceof CancelledError) {
      return { itemID, ok: false, taskId, error: "cancelled" };
    }
    const x = { taskId };
    if (e instanceof NetworkError)
      return fail(
        line,
        itemID,
        "server-unreachable",
        "flow-error-server-down",
        {
          args: { serverUrl: prefs.serverUrl },
          ...x,
        },
      );
    if (e instanceof TimeoutError)
      return fail(line, itemID, "poll-timeout", "flow-error-poll-timeout", x);
    if (e instanceof BootstrapError)
      return fail(
        line,
        itemID,
        `bootstrap-failed: ${e.detail}`,
        "flow-error-bootstrap",
        { args: { detail: e.detail }, ...x },
      );
    if (
      e instanceof ApiError &&
      e.status === 400 &&
      taskId === undefined &&
      (e.code === "invalid_arxiv_id" || /\binvalid arxiv id\b/i.test(e.detail))
    )
      return fail(
        line,
        itemID,
        `invalid-arxiv-id: ${e.detail}`,
        "flow-error-invalid-arxiv-id",
        { args: { detail: e.detail }, ...x },
      );
    if (e instanceof ApiError)
      return fail(
        line,
        itemID,
        `api-error-${e.status}: ${e.detail}`,
        "flow-error-api",
        { args: { status: e.status, detail: e.detail }, ...x },
      );
    return fail(
      line,
      itemID,
      `unexpected: ${errText(e)}`,
      "flow-error-unexpected",
      { args: { message: errText(e) }, ...x },
    );
  }
}

// ---------------------------------------------------------------- exports

/**
 * Translate one item, writing its row into `batch` (an ad-hoc single-item
 * batch is created and closed when omitted — keeps the API self-contained).
 */
export async function translateItem(
  item: Zotero.Item,
  batch?: Batch,
  signal: CancelSignal | undefined = pluginSignal(),
): Promise<FlowResult> {
  const itemID = item.id;
  if (signal?.aborted) {
    return { itemID, ok: false, error: "cancelled" };
  }
  const own = batch ?? createBatch();
  let result: FlowResult;
  if (inflight.has(itemID)) {
    const line = openLine(
      own,
      itemID,
      shortTitle(fieldText(item, "title")) ||
        extractArxivId(item) ||
        `#${itemID}`,
    );
    endLine(line, "fail", t("flow-error-inflight"));
    result = { itemID, ok: false, error: "already-inflight" };
  } else {
    inflight.add(itemID);
    try {
      result = await run(item, own, signal);
    } catch (e) {
      if (e instanceof CancelledError) {
        result = { itemID, ok: false, error: "cancelled" };
      } else {
        const m = errText(e);
        // run() already wrote a row for every reachable failure; this catch is
        // for throws before the row existed (pref/field plumbing) — add one.
        const line = openLine(own, itemID, `#${itemID}`);
        endLine(line, "fail", t("flow-error-unexpected", { message: m }));
        result = { itemID, ok: false, error: `unexpected: ${m}` };
      }
    } finally {
      inflight.delete(itemID);
    }
  }
  if (!batch && result.error !== "cancelled") closeBatch(own, [result]);
  return result;
}

/** Sequential batch: one shared window, batchDelayMs between items. */
export async function translateItems(
  items: Zotero.Item[],
  signal: CancelSignal | undefined = pluginSignal(),
): Promise<FlowResult[]> {
  const { batchDelayMs } = loadPrefs();
  const batch = createBatch();
  const results: FlowResult[] = [];
  for (let i = 0; i < items.length; i++) {
    if (signal?.aborted) break;
    const res = await translateItem(items[i], batch, signal);
    results.push(res);
    if (signal?.aborted || res.error === "cancelled") break;
    if (i < items.length - 1) {
      try {
        await sleep(batchDelayMs, signal);
      } catch (e) {
        if (e instanceof CancelledError) break;
        throw e;
      }
    }
  }
  if (!signal?.aborted) closeBatch(batch, results);
  return results;
}

/** Launch the SPA reader for an already-translated item; false when unmarked. */
export function openInReader(item: Zotero.Item): boolean {
  const taskId = getTexlateMark(item);
  if (!taskId) return false;
  try {
    Zotero.launchURL(createClient(loadPrefs()).readerUrl(taskId));
    return true;
  } catch (e) {
    ztoolkit.log("openInReader launchURL failed:", e);
    return false;
  }
}
