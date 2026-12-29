import { createSignal, For, Show } from "solid-js";
import type { LibraryGroup } from "../api/client";
import Dialog, { ConfirmDialog } from "../components/Dialog";
import Icon from "../components/Icon";
import { fmt, t } from "../i18n";
import type { LibraryController } from "./controller";

export default function Groups(props: { catalog: LibraryController }) {
    const c = () => props.catalog;
    const w = t.workspace;
    const [remove, setRemove] = createSignal<LibraryGroup>();
    const [name, setName] = createSignal("");
    const label = () =>
        c().editor()?.group
            ? w.rename
            : c().editor()?.task
              ? w.createAndMove
              : w.addGroup;
    const submit = async () => {
        const editing = c().editor();
        if (!editing || !name().trim()) return;
        const ok = await c().edit(
            editing.group
                ? { action: "rename", group_id: editing.group.id, name: name() }
                : { action: "create", name: name(), task_id: editing.task },
        );
        if (ok) c().setEditor(undefined);
    };
    const filter = (
        id: string,
        title: string,
        icon: "folder" | "bookRefs" | "sparkle" | "grid",
    ) => (
        <button
            class="group-choice"
            type="button"
            aria-pressed={c().selected() === id}
            onClick={() => c().select(id)}
        >
            <Icon name={icon} size={16} />
            <span>{title}</span>
            <Show when={id}>
                <small>{c().counts().get(id) ?? 0}</small>
            </Show>
        </button>
    );
    return (
        <aside class="library-groups" aria-label={w.groups}>
            <Show
                when={!c().failure()}
                fallback={
                    <button class="btn-ghost" onClick={() => void c().load()}>
                        {w.refresh}
                    </button>
                }
            >
                <div class="group-heading">
                    <strong>{w.groups}</strong>
                    <Show
                        when={c()
                            .groups()
                            .find((g) => g.id === c().selected())}
                    >
                        {(group) => (
                            <>
                                <button
                                    class="icon-action"
                                    type="button"
                                    aria-label={w.rename}
                                    title={w.rename}
                                    onClick={() =>
                                        c().setEditor({ group: group() })
                                    }
                                >
                                    <Icon name="edit" size={15} />
                                </button>
                                <button
                                    class="icon-action"
                                    type="button"
                                    aria-label={w.removeGroup}
                                    title={w.removeGroup}
                                    onClick={() => setRemove(group())}
                                >
                                    <Icon name="trash" size={15} />
                                </button>
                            </>
                        )}
                    </Show>
                    <button
                        class="icon-action"
                        type="button"
                        aria-label={w.addGroup}
                        title={w.addGroup}
                        onClick={() => c().setEditor({})}
                    >
                        <Icon name="plus" size={18} />
                    </button>
                </div>
                <div class="group-choices">
                    {filter("", w.allPapers, "bookRefs")}
                    <Show
                        when={
                            c().counts().get("suggestions") ||
                            c().selected() === "suggestions"
                        }
                    >
                        {filter("suggestions", w.smart, "sparkle")}
                    </Show>
                    <Show when={c().groups().length}>
                        {filter("unfiled", w.unfiled, "grid")}
                    </Show>
                    <For each={c().groups()}>
                        {(group) => filter(group.id, group.name, "folder")}
                    </For>
                </div>
                <p>
                    {c().groups().length || c().counts().get("suggestions")
                        ? w.preferences
                        : w.cold}
                </p>
            </Show>
            <Dialog
                open={!!c().editor()}
                ariaLabel={label()}
                onClose={() => c().setEditor(undefined)}
                busy={c().busy()}
            >
                <form
                    class="tx-confirm-box group-form"
                    onSubmit={(e) => {
                        e.preventDefault();
                        void submit();
                    }}
                >
                    <h2 class="tx-confirm-title">{label()}</h2>
                    <input
                        ref={(el) => {
                            setName(c().editor()?.group?.name ?? "");
                            queueMicrotask(() => el.select());
                        }}
                        placeholder={w.groupName}
                        aria-label={w.groupName}
                        maxLength={80}
                        value={name()}
                        onInput={(e) => setName(e.currentTarget.value)}
                        required
                    />
                    <div class="tx-confirm-foot">
                        <button
                            type="button"
                            class="btn-ghost"
                            disabled={c().busy()}
                            onClick={() => c().setEditor(undefined)}
                        >
                            {w.cancel}
                        </button>
                        <button
                            class="btn-primary"
                            disabled={!name().trim() || c().busy()}
                        >
                            {w.save}
                        </button>
                    </div>
                </form>
            </Dialog>
            <ConfirmDialog
                open={!!remove()}
                title={w.removeGroup}
                description={fmt(w.confirmDelete, {
                    name: remove()?.name ?? "",
                })}
                confirmLabel={w.removeGroup}
                onCancel={() => setRemove(undefined)}
                busy={c().busy()}
                onConfirm={() =>
                    void c()
                        .edit({ action: "delete", group_id: remove()?.id })
                        .then((ok) => {
                            if (ok) setRemove(undefined);
                        })
                }
            />
        </aside>
    );
}
