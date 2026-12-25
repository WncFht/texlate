// Dialog —— 全站统一原生 <dialog> 弹窗与确认框（<Portal> 挂载为 document.body
// 兄弟节点，避免嵌套弹窗点击穿透；showModal 守卫兼容 jsdom；busy 期屏蔽 Esc/遮罩关闭）。

import { createEffect, onCleanup, onMount, Show, type JSX } from "solid-js";
import { Portal } from "solid-js/web";
import { t } from "../i18n";

export interface DialogProps {
    open: boolean;
    onClose(): void;
    busy?: boolean;
    variant?: "modal" | "drawer";
    role?: "dialog" | "alertdialog";
    ariaLabel: string;
    class?: string;
    children: JSX.Element;
}

function openNative(el: HTMLDialogElement) {
    if (el.open) return;
    if (typeof el.showModal === "function") el.showModal();
    else el.setAttribute("open", "");
}

function closeNative(el: HTMLDialogElement) {
    if (!el.open && !el.hasAttribute("open")) return;
    if (typeof el.close === "function") el.close();
    else el.removeAttribute("open");
}

function DialogBody(props: Omit<DialogProps, "open">) {
    let dialogEl!: HTMLDialogElement;
    let backdropDown = false;
    const prevFocus =
        typeof document !== "undefined"
            ? (document.activeElement as HTMLElement | null)
            : null;

    onMount(() => {
        openNative(dialogEl);
    });

    onCleanup(() => {
        closeNative(dialogEl);
        if (prevFocus && typeof prevFocus.focus === "function") {
            try {
                prevFocus.focus();
            } catch {
                /* 原焦点节点已卸载 */
            }
        }
    });

    return (
        <Portal>
            <dialog
                ref={(el) => (dialogEl = el)}
                class={`tx-dialog tx-dialog-${props.variant ?? "modal"}${props.class ? ` ${props.class}` : ""}`}
                role={props.role}
                aria-modal="true"
                aria-label={props.ariaLabel}
                onCancel={(e) => {
                    e.preventDefault();
                    if (!props.busy) props.onClose();
                }}
                onPointerDown={(e) => {
                    backdropDown = e.target === e.currentTarget;
                }}
                onClick={(e) => {
                    const allow = backdropDown && e.target === e.currentTarget;
                    backdropDown = false;
                    if (allow && !props.busy) {
                        props.onClose();
                    }
                }}
            >
                {props.children}
            </dialog>
        </Portal>
    );
}

export default function Dialog(props: DialogProps) {
    return (
        <Show when={props.open}>
            <DialogBody
                onClose={props.onClose}
                busy={props.busy}
                variant={props.variant}
                role={props.role}
                ariaLabel={props.ariaLabel}
                class={props.class}
            >
                {props.children}
            </DialogBody>
        </Show>
    );
}

export interface ConfirmDialogProps {
    open: boolean;
    title: string;
    description: string;
    confirmLabel: string;
    cancelLabel?: string;
    danger?: boolean;
    busy?: boolean;
    onConfirm(): void;
    onCancel(): void;
}

export function ConfirmDialog(props: ConfirmDialogProps) {
    let cancelBtn: HTMLButtonElement | undefined;
    createEffect(() => {
        if (props.open) queueMicrotask(() => cancelBtn?.focus());
    });
    return (
        <Dialog
            open={props.open}
            onClose={props.onCancel}
            busy={props.busy}
            role="alertdialog"
            ariaLabel={props.title}
        >
            <div class="tx-confirm-box">
                <h3 class="tx-confirm-title">{props.title}</h3>
                <p class="tx-confirm-desc">{props.description}</p>
                <div class="tx-confirm-foot">
                    <button
                        type="button"
                        class="btn-ghost"
                        autofocus
                        ref={(el) => (cancelBtn = el)}
                        disabled={props.busy}
                        onClick={() => props.onCancel()}
                    >
                        {props.cancelLabel ?? t.home.cancel}
                    </button>
                    <button
                        type="button"
                        class="btn-primary"
                        classList={{ "btn-danger": !!props.danger }}
                        disabled={props.busy}
                        onClick={() => props.onConfirm()}
                    >
                        {props.confirmLabel}
                    </button>
                </div>
            </div>
        </Dialog>
    );
}
