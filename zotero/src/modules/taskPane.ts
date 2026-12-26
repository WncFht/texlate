/**
 * taskPane.ts — "TeXlate" collapsible section in the right item pane: the
 * live task list with real progress bars.
 *
 * This is the primary progress surface. The floating ProgressWindow is a
 * `dependent=yes` child window that macOS z-orders under the main window —
 * clicking Zotero buries it — so live progress lives here instead and the
 * window degrades to a completion toast (progress.ts).
 *
 * The section is process-global, not per-item: it shows every in-flight
 * and recently-finished task regardless of which item is selected, so
 * onItemChange only re-asserts enabled. Registration happens once at
 * startup (hooks.ts); pluginID makes Zotero drop the section on
 * disable/remove, and each mounted section body patches existing rows
 * in-place by itemID so 2s poll updates preserve scroll, selection, and hover.
 */

import { config } from "../../package.json";
import { t } from "../utils/locale";

const HTML_NS = "http://www.w3.org/1999/xhtml";
const ICON = `chrome://${config.addonRef}/content/icons/menu-icon.svg`;
/** Oldest terminal rows beyond this cap are dropped — the list stays short. */
const MAX_TERMINAL = 15;

interface PaneTask {
  itemID: number;
  title: string;
  text: string;
  /** 0..100 determinate; null = indeterminate (bootstrap/status phases). */
  progress: number | null;
  state: "running" | "success" | "fail";
  /** Optional published compile engine badge (shown on completion). */
  engine?: string;
}

interface RowEls {
  row: HTMLDivElement;
  titleEl: HTMLDivElement;
  statusRowEl: HTMLDivElement;
  statusEl: HTMLSpanElement;
  badgeEl: HTMLSpanElement | null;
  barEl: HTMLProgressElement | null;
}

interface MountedPane {
  doc: Document;
  body: HTMLDivElement;
  setSummary: (summary: string) => void;
  rows: Map<number, RowEls>;
  emptyEl: HTMLDivElement | null;
}

const tasks = new Map<number, PaneTask>(); // insertion order = display order
const mounted = new Set<MountedPane>();

// createElementNS resolves to plain Element in this dom lib — assert the
// concrete HTMLElement types the XHTML names imply.
function createRow(doc: Document): RowEls {
  const row = doc.createElementNS(HTML_NS, "div") as HTMLDivElement;
  row.style.cssText =
    "display:flex;flex-direction:column;gap:2px;padding:5px 2px;" +
    "border-bottom:1px solid var(--fill-quinary, rgba(0,0,0,.08));";

  const titleEl = doc.createElementNS(HTML_NS, "div") as HTMLDivElement;
  titleEl.style.cssText =
    "font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;";

  const statusRowEl = doc.createElementNS(HTML_NS, "div") as HTMLDivElement;
  statusRowEl.style.cssText =
    "display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:.93em;";

  const statusEl = doc.createElementNS(HTML_NS, "span") as HTMLSpanElement;
  statusRowEl.appendChild(statusEl);

  row.append(titleEl, statusRowEl);
  return {
    row,
    titleEl,
    statusRowEl,
    statusEl,
    badgeEl: null,
    barEl: null,
  };
}

function patchRow(doc: Document, els: RowEls, task: PaneTask): void {
  if (els.titleEl.textContent !== task.title) {
    els.titleEl.textContent = task.title;
  }
  const mark =
    task.state === "success" ? "✓ " : task.state === "fail" ? "✗ " : "";
  const nextStatus = mark + task.text;
  if (els.statusEl.textContent !== nextStatus) {
    els.statusEl.textContent = nextStatus;
  }
  const nextColor =
    task.state === "fail"
      ? "var(--accent-red, #c62828)"
      : "var(--fill-secondary)";
  if (els.statusEl.style.color !== nextColor) {
    els.statusEl.style.color = nextColor;
  }

  if (task.engine) {
    if (!els.badgeEl) {
      const badge = doc.createElementNS(HTML_NS, "span") as HTMLSpanElement;
      badge.style.cssText =
        "font-size:.82em;font-family:monospace;padding:0 4px;border-radius:3px;" +
        "border:1px solid var(--fill-quinary, rgba(0,0,0,.15));" +
        "color:var(--fill-secondary);";
      els.statusRowEl.appendChild(badge);
      els.badgeEl = badge;
    }
    if (els.badgeEl.textContent !== task.engine) {
      els.badgeEl.textContent = task.engine;
    }
  } else if (els.badgeEl) {
    els.badgeEl.remove();
    els.badgeEl = null;
  }

  if (task.state === "running") {
    if (!els.barEl) {
      const bar = doc.createElementNS(
        HTML_NS,
        "progress",
      ) as HTMLProgressElement;
      bar.max = 100;
      bar.style.width = "100%";
      els.row.appendChild(bar);
      els.barEl = bar;
    }
    if (task.progress !== null) {
      els.barEl.value = task.progress;
    } else {
      els.barEl.removeAttribute("value");
    }
  } else if (els.barEl) {
    els.barEl.remove();
    els.barEl = null;
  }
}

/** Patch a mounted pane in-place by itemID without calling replaceChildren(). */
function syncPane(pane: MountedPane): void {
  const { doc, body, rows } = pane;

  // Drop stale DOM rows whose itemID was evicted or removed.
  for (const [id, els] of rows) {
    if (!tasks.has(id)) {
      els.row.remove();
      rows.delete(id);
    }
  }

  if (tasks.size === 0) {
    if (!pane.emptyEl) {
      const empty = doc.createElementNS(HTML_NS, "div") as HTMLDivElement;
      empty.textContent = t("taskpane-empty");
      empty.style.cssText = "padding:4px 2px;color:var(--fill-secondary);";
      pane.emptyEl = empty;
    }
    if (pane.emptyEl.parentNode !== body) {
      body.appendChild(pane.emptyEl);
    }
  } else {
    if (pane.emptyEl) {
      pane.emptyEl.remove();
      pane.emptyEl = null;
    }
    let cursor: Node | null = body.firstChild;
    for (const task of tasks.values()) {
      let els = rows.get(task.itemID);
      if (!els) {
        els = createRow(doc);
        rows.set(task.itemID, els);
      }
      patchRow(doc, els, task);
      if (els.row !== cursor) {
        body.insertBefore(els.row, cursor);
      } else {
        cursor = cursor.nextSibling;
      }
    }
  }

  let running = 0;
  for (const task of tasks.values()) if (task.state === "running") running++;
  pane.setSummary(
    running > 0 ? t("taskpane-running-count", { count: running }) : "",
  );
}

function renderAll(): void {
  for (const pane of mounted) syncPane(pane);
}

/** Open (or reopen, on retry) the task's row. */
export function openTask(itemID: number, title: string): void {
  tasks.delete(itemID); // re-set moves a retried row to the end
  tasks.set(itemID, {
    itemID,
    title,
    text: "",
    progress: null,
    state: "running",
  });
  renderAll();
}

/** Update the row's status text; null progress = indeterminate bar. */
export function updateTask(
  itemID: number,
  text: string,
  progress: number | null,
): void {
  const task = tasks.get(itemID);
  if (!task) return;
  task.text = text;
  task.progress = progress;
  renderAll();
}

/** Flip the row to a terminal state and enforce the terminal-row cap. */
export function endTask(
  itemID: number,
  ok: boolean,
  text: string,
  engine?: string,
): void {
  const task = tasks.get(itemID);
  if (!task) return;
  task.text = text;
  task.state = ok ? "success" : "fail";
  task.engine = engine;
  let terminal = 0;
  for (const t2 of tasks.values()) if (t2.state !== "running") terminal++;
  if (terminal > MAX_TERMINAL) {
    const overflow = terminal - MAX_TERMINAL;
    let dropped = 0;
    for (const t2 of tasks.values()) {
      if (dropped >= overflow) break;
      if (t2.state !== "running") {
        tasks.delete(t2.itemID);
        dropped++;
      }
    }
  }
  renderAll();
}

/**
 * Register the section once for the whole plugin (not per window).
 * l10n convention: header label needs a `.label` attribute message, the
 * sidenav rail button needs `.tooltiptext` — bare values land in
 * textContent, which XUL toolbarbutton/collapsible-section don't render.
 */
export function registerTaskPane(): void {
  try {
    Zotero.ItemPaneManager.registerSection({
      paneID: "texlate-tasks",
      pluginID: config.addonID,
      sidenav: {
        l10nID: `${config.addonRef}-taskpane-sidenav`,
        icon: ICON,
      },
      header: {
        l10nID: `${config.addonRef}-taskpane`,
        icon: ICON,
      },
      onInit: ({ doc, body, setEnabled, setSectionSummary }) => {
        setEnabled(true);
        const pane: MountedPane = {
          doc,
          body,
          setSummary: (s) => void setSectionSummary(s),
          rows: new Map(),
          emptyEl: null,
        };
        mounted.add(pane);
        syncPane(pane);
      },
      onDestroy: ({ body }) => {
        for (const pane of mounted) {
          if (pane.body === body) mounted.delete(pane);
        }
      },
      // Required by runtime optionTypeDefinition in both Zotero 7 and 10
      // (the zotero-types d.ts wrongly marks it optional — omitting it
      // throws "Option must have onRender" and registration silently
      // fails, which is exactly how this pane went missing on first ship).
      // The body element persists across renders; sync in-place without
      // tearing down existing row nodes.
      onRender: ({ body }) => {
        for (const pane of mounted) {
          if (pane.body === body) syncPane(pane);
        }
      },
      // Task list is global, not item-scoped — always stay enabled.
      onItemChange: ({ setEnabled }) => {
        setEnabled(true);
      },
    });
  } catch (e) {
    ztoolkit.log("taskpane: registerSection failed", e);
  }
}
