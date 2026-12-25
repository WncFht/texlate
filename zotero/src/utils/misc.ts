/**
 * misc.ts — small shared helpers (sandbox-safe cancellation, async sleep,
 * error→text, item field read).
 */

import { CancelledError, NetworkError, type CancelSignal } from "../contracts";

/**
 * Tiny sandbox-safe cancellation source (no reliance on global AbortController,
 * which is absent in Zotero's plugin sandbox).
 */
export class CancelSource {
  private _aborted = false;
  private readonly listeners = new Set<() => void>();
  readonly signal: CancelSignal;

  constructor() {
    const getAborted = () => this._aborted;
    this.signal = {
      get aborted(): boolean {
        return getAborted();
      },
      onAbort: (cb: () => void): (() => void) => {
        if (this._aborted) {
          cb();
          return () => {};
        }
        this.listeners.add(cb);
        return () => {
          this.listeners.delete(cb);
        };
      },
    };
  }

  get aborted(): boolean {
    return this._aborted;
  }

  abort(): void {
    if (this._aborted) return;
    this._aborted = true;
    for (const cb of [...this.listeners]) {
      try {
        cb();
      } catch {
        /* abort listeners must not throw out of shutdown */
      }
    }
    this.listeners.clear();
  }
}

export function pluginSignal(): CancelSignal | undefined {
  return typeof addon !== "undefined" ? addon?.data?.cancel?.signal : undefined;
}

export function throwIfAborted(signal?: CancelSignal): void {
  if (signal?.aborted) throw new CancelledError();
}

export function sleep(ms: number, signal?: CancelSignal): Promise<void> {
  if (signal?.aborted) return Promise.reject(new CancelledError());
  // Bare setTimeout/clearTimeout are the real runtime functions —
  // Zotero.setTimeout is declared in zotero.d.ts but absent in Zotero 9.
  return new Promise((resolve, reject) => {
    let off: (() => void) | undefined;
    const id = setTimeout(() => {
      off?.();
      resolve();
    }, ms);
    if (signal) {
      off = signal.onAbort(() => {
        clearTimeout(id);
        reject(new CancelledError());
      });
    }
  });
}

/**
 * Error → single-line message for machine codes and logs. NetworkError is
 * prefixed `unreachable:` — the same marker selftest.stepErrText uses — so
 * transport failures stay attributable in attach reasons and flow logs.
 * Other subclasses keep bare message pass-through (pinned by
 * test/utils.test.ts); the `Name:` prefix variant stays selftest-local.
 */
export function errText(e: unknown): string {
  if (e instanceof NetworkError) return `unreachable: ${e.message}`;
  return e instanceof Error ? e.message : String(e);
}

/**
 * getField tolerant of non-regular items, plain objects, and odd values.
 * Returns "" for anything missing or throwing — callers that need to
 * distinguish absent from empty shouldn't use this.
 */
export function fieldText(item: Zotero.Item, name: string): string {
  try {
    if (typeof item.getField !== "function") return "";
    const v: unknown = item.getField(name as _ZoteroTypes.Item.ItemField);
    if (v === null || v === undefined) return "";
    return typeof v === "string" ? v : String(v);
  } catch {
    return "";
  }
}
