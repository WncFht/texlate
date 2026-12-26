/**
 * prefs.ts — TexlatePrefs loading + the inline settings pane.
 *
 * The pane (addon/content/preferences.xhtml, loaded into Zotero's own
 * settings window by PreferencePanes.register) hosts the form directly —
 * no dialog: initPrefsPane hydrates each control from Zotero.Prefs and
 * writes back on `change`, so edits apply immediately. apiKey is a
 * plaintext Zotero pref (README-documented).
 *
 * The check/start buttons act on the CURRENT field values, not saved
 * prefs — a user can type a URL and probe it before blurring the field.
 */
import { config, homepage } from "../../package.json";
import {
  ApiError,
  CancelledError,
  isLocalHealth,
  NetworkError,
  type ChannelsViewResponse,
  type HealthResponse,
  type ProbeReport,
  type TexlatePrefs,
} from "../contracts";
import { createClient } from "./client";
import { ensureServer, isLoopbackUrl } from "./bootstrap";
import { t } from "../utils/locale";
import { pluginSignal } from "../utils/misc";
import { getPref, setPref } from "../utils/prefStore";

type PrefKey = keyof _ZoteroTypes.Prefs["PluginPrefsMap"];

const STATUS_ID = "texlate-health-status";
const BUTTON_IDS = {
  check: "texlate-check",
  start: "texlate-start",
  endpoint: "texlate-check-endpoint",
} as const;

/**
 * SYNC: these defaults are duplicated as literals in addon/prefs.js —
 * Zotero loads prefs.js pre-bundle so it cannot import TS constants.
 * test/prefs.test.ts is the drift gate.
 */
const DEFAULTS = {
  serverUrl: "http://127.0.0.1:8765",
  apiKey: "",
  attachZhPdf: true,
  attachEnPdf: false,
  batchDelayMs: 1000,
  pollIntervalMs: 2000,
  pollTimeoutMs: 10800000,
  autoStart: true,
  bootstrapDataDir: "",
} as const;

type FieldKind = "text" | "number" | "checkbox";

/** pref key → control kind; element id is `texlate-${key}`. */
const FIELDS: ReadonlyArray<readonly [keyof typeof DEFAULTS, FieldKind]> = [
  ["serverUrl", "text"],
  ["apiKey", "text"],
  ["attachZhPdf", "checkbox"],
  ["attachEnPdf", "checkbox"],
  ["batchDelayMs", "number"],
  ["pollIntervalMs", "number"],
  ["pollTimeoutMs", "number"],
  ["autoStart", "checkbox"],
];

function num(v: unknown, fallback: number, min = 0): number {
  const n = Number(v);
  return Number.isFinite(n) && n >= min ? n : fallback;
}

function bool(v: unknown, fallback: boolean): boolean {
  if (typeof v === "boolean") return v;
  if (v === "true") return true;
  if (v === "false") return false;
  return fallback;
}

/** Trim + strip trailing slashes; empty falls back to local default. */
function normalizeServerUrl(v: unknown): string {
  const s = (typeof v === "string" ? v.trim() : "").replace(/\/+$/, "");
  return s || DEFAULTS.serverUrl;
}

/** Build TexlatePrefs from a raw pref map (Zotero.Prefs or live fields). */
function prefsFrom(raw: Record<string, unknown>): TexlatePrefs {
  const attachKinds: string[] = [];
  if (bool(raw.attachZhPdf, DEFAULTS.attachZhPdf)) attachKinds.push("zh.pdf");
  if (bool(raw.attachEnPdf, DEFAULTS.attachEnPdf)) attachKinds.push("en.pdf");
  return {
    serverUrl: normalizeServerUrl(raw.serverUrl),
    apiKey:
      typeof raw.apiKey === "string" ? raw.apiKey.trim() : DEFAULTS.apiKey,
    attachKinds,
    batchDelayMs: num(raw.batchDelayMs, DEFAULTS.batchDelayMs),
    pollIntervalMs: num(raw.pollIntervalMs, DEFAULTS.pollIntervalMs, 1),
    pollTimeoutMs: num(raw.pollTimeoutMs, DEFAULTS.pollTimeoutMs, 1),
    autoStart: bool(raw.autoStart, DEFAULTS.autoStart),
    bootstrapDataDir:
      typeof raw.bootstrapDataDir === "string"
        ? raw.bootstrapDataDir.trim()
        : DEFAULTS.bootstrapDataDir,
  };
}

export function loadPrefs(): TexlatePrefs {
  return prefsFrom({
    serverUrl: getPref("serverUrl"),
    apiKey: getPref("apiKey"),
    attachZhPdf: getPref("attachZhPdf"),
    attachEnPdf: getPref("attachEnPdf"),
    batchDelayMs: getPref("batchDelayMs"),
    pollIntervalMs: getPref("pollIntervalMs"),
    pollTimeoutMs: getPref("pollTimeoutMs"),
    autoStart: getPref("autoStart"),
    bootstrapDataDir: getPref("bootstrapDataDir"),
  });
}

// ---------------------------------------------------------------- inline pane

function fieldId(key: string): string {
  return `texlate-${key}`;
}

function fieldValue(el: Element, kind: FieldKind): unknown {
  if (kind === "checkbox") return (el as HTMLInputElement).checked;
  const v = (el as HTMLInputElement).value;
  if (kind === "number") {
    const n = Number(v);
    return Number.isFinite(n) && v !== "" ? n : undefined;
  }
  return v;
}

function writeField(
  el: Element,
  key: keyof typeof DEFAULTS,
  kind: FieldKind,
): void {
  const v = getPref(key as PrefKey);
  if (kind === "checkbox") {
    (el as HTMLInputElement).checked = bool(v, DEFAULTS[key] as boolean);
  } else {
    (el as HTMLInputElement).value = String(v ?? DEFAULTS[key]);
  }
}

/** Read live control values (unsaved edits included) into TexlatePrefs. */
export function panePrefs(doc: Document): TexlatePrefs {
  const raw: Record<string, unknown> = {
    bootstrapDataDir: getPref("bootstrapDataDir"),
  };
  for (const [key, kind] of FIELDS) {
    const el = doc.getElementById(fieldId(key));
    if (el) raw[key] = fieldValue(el, kind);
  }
  return prefsFrom(raw);
}

function isAliveDoc(doc: Document): boolean {
  return !doc.defaultView?.closed;
}

function say(doc: Document, msg: string): void {
  if (!isAliveDoc(doc)) return;
  const el = doc.getElementById(STATUS_ID);
  if (el) el.textContent = msg;
}

/** Format LocalHealthResponse or ServerHealthResponse into a status message. */
export function formatHealthStatus(res: HealthResponse): string {
  if (!res.ok) return t("prefs-health-bad");
  if (isLocalHealth(res)) {
    return t("prefs-health-ok", { version: res.version });
  }
  return t("prefs-health-ok-remote", { queue: res.queue_depth ?? 0 });
}

/** Disable local-only controls (autoStart checkbox and Start button) for remote URLs. */
function syncLoopbackControls(doc: Document, busy = false): void {
  if (!isAliveDoc(doc)) return;
  const local = isLoopbackUrl(panePrefs(doc).serverUrl);
  const autoStart = doc.getElementById(
    fieldId("autoStart"),
  ) as HTMLInputElement | null;
  if (autoStart) autoStart.disabled = !local;
  const startBtn = doc.getElementById(
    BUTTON_IDS.start,
  ) as HTMLButtonElement | null;
  if (startBtn) startBtn.disabled = busy || !local;
}

function setButtonsDisabled(doc: Document, disabled: boolean): void {
  if (!isAliveDoc(doc)) return;
  for (const id of Object.values(BUTTON_IDS)) {
    const btn = doc.getElementById(id) as HTMLButtonElement | null;
    if (btn) btn.disabled = disabled;
  }
  if (!disabled) syncLoopbackControls(doc, false);
}

async function checkConnection(doc: Document): Promise<void> {
  say(doc, t("prefs-checking"));
  try {
    const res = await createClient(panePrefs(doc)).health();
    say(doc, formatHealthStatus(res));
  } catch (e) {
    say(
      doc,
      e instanceof NetworkError
        ? t("prefs-health-down")
        : t("prefs-health-bad"),
    );
  }
}

// -------------------------------------------------------- channel probing

const PROBE_OK_STAGE1 = new Set(["ok", "no_models_dir"]);
const PROBE_LINE_MAX = 3;

function currentLocale(): string {
  try {
    return typeof Zotero !== "undefined" && typeof Zotero.locale === "string"
      ? Zotero.locale
      : "";
  } catch {
    return "";
  }
}

/**
 * Pick the channel id to probe from ChannelsViewResponse: prefer an explicitly
 * pinned route channel, then active_id, then the first enabled channel, then
 * the first entry overall. Returns "" when empty.
 */
export function pickProbeTarget(view: ChannelsViewResponse): string {
  const pinned = view.route?.channel_id;
  if (pinned && pinned !== "auto") return pinned;
  return (
    view.active_id ||
    view.channels.find((c) => c.enabled)?.id ||
    view.channels[0]?.id ||
    ""
  );
}

/**
 * Format a ProbeReport into { ok, label }. The label contains raw English
 * verdict tokens embedded into localized prefs-probe-ok/-bad templates.
 * A failed stage1 fails the probe; otherwise at least one model must be
 * usable, or every model's `uid=verdict` is listed.
 */
export function summarizeProbe(
  rep: ProbeReport,
  locale: string = currentLocale(),
): {
  ok: boolean;
  label: string;
} {
  const zh = locale.toLowerCase().startsWith("zh");
  const colon = zh ? "：" : ": ";
  const sep = zh ? "、" : ", ";
  const s1 = rep.stage1;
  const verdict = s1?.verdict || "unreachable";
  const detail = s1?.detail ? `${colon}${s1.detail}` : "";
  if (!PROBE_OK_STAGE1.has(verdict))
    return { ok: false, label: `stage1=${verdict}${detail}` };
  const models = Object.entries(rep.models ?? {});
  if (models.length === 0)
    return { ok: true, label: `stage1=${verdict}${detail}` };
  const usable = models.filter(([, m]) => m.verdict === "usable");
  if (usable.length === 0)
    return {
      ok: false,
      label: models.map(([u, m]) => `${u}=${m.verdict}`).join(" "),
    };
  const parts = usable
    .slice(0, PROBE_LINE_MAX)
    .map(([u, m]) => (m.latency_s != null ? `${u} ${m.latency_s}s` : u));
  if (usable.length > PROBE_LINE_MAX)
    parts.push(`+${usable.length - PROBE_LINE_MAX}`);
  return { ok: true, label: parts.join(sep) };
}

async function checkChannel(doc: Document): Promise<void> {
  say(doc, t("prefs-probing"));
  const client = createClient(panePrefs(doc));
  try {
    const view = await client.listChannels();
    const pid = pickProbeTarget(view);
    if (!pid) {
      say(doc, t("prefs-probe-none"));
      return;
    }
    const rep = await client.probeChannel(pid);
    const s = summarizeProbe(rep);
    say(
      doc,
      t(s.ok ? "prefs-probe-ok" : "prefs-probe-bad", { detail: s.label }),
    );
  } catch (e) {
    say(
      doc,
      e instanceof ApiError && e.status === 403
        ? t("prefs-probe-forbidden")
        : e instanceof NetworkError
          ? t("prefs-health-down")
          : t("prefs-health-bad"),
    );
  }
}

async function startServer(doc: Document): Promise<void> {
  const prefs = panePrefs(doc);
  if (!isLoopbackUrl(prefs.serverUrl)) {
    say(doc, t("prefs-start-remote-disabled"));
    return;
  }
  try {
    const client = createClient(prefs);
    await ensureServer(prefs, (msg) => say(doc, msg), pluginSignal());
    const res = await client.health();
    say(doc, formatHealthStatus(res));
  } catch (e) {
    if (e instanceof CancelledError) return;
    say(
      doc,
      t("flow-error-bootstrap", {
        detail: e instanceof Error ? e.message : String(e),
      }),
    );
  }
}

/**
 * preferences.xhtml groupbox onload entry: hydrate controls from prefs,
 * write back on `change` (auto-save), wire the three action buttons with an
 * in-flight lock so concurrent clicks can't race status writes.
 */
export function initPrefsPane(doc: Document): void {
  let busy = false;
  for (const [key, kind] of FIELDS) {
    const el = doc.getElementById(fieldId(key));
    if (!el) continue;
    writeField(el, key, kind);
    el.addEventListener("change", () => {
      const v = fieldValue(el, kind);
      if (v !== undefined) setPref(key as PrefKey, v as never);
      if (key === "serverUrl") syncLoopbackControls(doc, busy);
    });
    if (key === "serverUrl") {
      el.addEventListener("input", () => syncLoopbackControls(doc, busy));
    }
  }
  syncLoopbackControls(doc, false);
  const runAction = (fn: (d: Document) => Promise<void>) => {
    if (busy) return;
    busy = true;
    setButtonsDisabled(doc, true);
    void fn(doc).finally(() => {
      busy = false;
      setButtonsDisabled(doc, false);
    });
  };
  doc
    .getElementById(BUTTON_IDS.check)
    ?.addEventListener("click", () => runAction(checkConnection));
  doc
    .getElementById(BUTTON_IDS.endpoint)
    ?.addEventListener("click", () => runAction(checkChannel));
  doc
    .getElementById(BUTTON_IDS.start)
    ?.addEventListener("click", () => runAction(startServer));
}

export function registerPrefsPane(): void {
  void Zotero.PreferencePanes.register({
    pluginID: config.addonID,
    src: rootURI + "content/preferences.xhtml",
    label: t("prefs-title"),
    image: `chrome://${config.addonRef}/content/icons/favicon.png`,
    helpURL: homepage,
  }).catch((e: unknown) => {
    ztoolkit.log("PreferencePanes.register failed:", e);
  });
}
