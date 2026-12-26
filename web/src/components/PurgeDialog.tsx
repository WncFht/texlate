// PurgeDialog —— 「删除已结束任务」确认框（复用原生 <Dialog>）。

import { createSignal, onMount } from "solid-js";
import Dialog from "./Dialog";
import { t } from "../i18n";

export default function PurgeDialog(props: {
    doneCount: number;
    failedCount: number;
    busy: boolean;
    onCancel(): void;
    onConfirm(sel: { done: boolean; failed: boolean }): void;
}) {
    const [selDone, setSelDone] = createSignal(true);
    const [selFailed, setSelFailed] = createSignal(true);
    const n = () =>
        (selDone() ? props.doneCount : 0) +
        (selFailed() ? props.failedCount : 0);
    let cancelBtn: HTMLButtonElement | undefined;
    onMount(() => {
        queueMicrotask(() => cancelBtn?.focus());
    });
    return (
        <Dialog
            open={true}
            onClose={props.onCancel}
            busy={props.busy}
            role="alertdialog"
            ariaLabel={t.home.purgeTitle}
        >
            <div class="purge-box">
                <h2 class="purge-title">{t.home.purgeTitle}</h2>
                <p class="purge-desc">{t.home.purgeDesc}</p>
                <div class="purge-opts">
                    <label class="purge-opt">
                        <input
                            type="checkbox"
                            checked={selDone()}
                            disabled={props.busy || props.doneCount === 0}
                            onChange={(e) =>
                                setSelDone(e.currentTarget.checked)
                            }
                        />
                        {t.home.purgeScopeDone.replace(
                            "{n}",
                            String(props.doneCount),
                        )}
                    </label>
                    <label class="purge-opt">
                        <input
                            type="checkbox"
                            checked={selFailed()}
                            disabled={props.busy || props.failedCount === 0}
                            onChange={(e) =>
                                setSelFailed(e.currentTarget.checked)
                            }
                        />
                        {t.home.purgeScopeFailed.replace(
                            "{n}",
                            String(props.failedCount),
                        )}
                    </label>
                </div>
                <div class="purge-foot">
                    <button
                        type="button"
                        class="btn-ghost purge-cancel"
                        autofocus
                        ref={(el) => (cancelBtn = el)}
                        disabled={props.busy}
                        onClick={() => props.onCancel()}
                    >
                        {t.home.cancel}
                    </button>
                    <button
                        type="button"
                        class="btn-primary btn-danger purge-confirm"
                        disabled={props.busy || n() === 0}
                        onClick={() =>
                            props.onConfirm({
                                done: selDone(),
                                failed: selFailed(),
                            })
                        }
                    >
                        {props.busy
                            ? t.home.purgeBusy
                            : (n() === 1
                                  ? t.home.purgeDoOne
                                  : t.home.purgeDo
                              ).replace("{n}", String(n()))}
                    </button>
                </div>
            </div>
        </Dialog>
    );
}
