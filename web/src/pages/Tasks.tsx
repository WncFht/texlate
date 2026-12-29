// 论文库使用全站任务索引，切换页面时复用已加载的任务。
import { onMount, Show } from "solid-js";
import { taskStore } from "../stores/tasks";
import { createLibrary } from "../library/controller";
import Groups from "../library/Groups";
import { groupPapers } from "../library";
import TaskList from "../components/TaskList";
import { labelColon, t } from "../i18n";

export default function Tasks() {
    onMount(() => void taskStore.ensureFresh());
    const catalog = createLibrary(() => taskStore.state.tasks);

    return (
        <main class="page paper-library">
            <h1 class="page-title">
                {t.home.tasks}
                <Show
                    when={
                        taskStore.state.loaded &&
                        taskStore.state.tasks.length > 0
                    }
                >
                    <span class="task-count">
                        {groupPapers(taskStore.state.tasks).size}
                    </span>
                </Show>
            </h1>
            <Show when={taskStore.state.loadError}>
                {(err) => (
                    <p class="form-error">
                        {labelColon(t.home.loadFailed)}
                        {err()}{" "}
                        <button
                            type="button"
                            class="btn-ghost"
                            onClick={() => void taskStore.refresh()}
                        >
                            {t.home.retry}
                        </button>
                    </p>
                )}
            </Show>
            {/* 未加载完成先骨架——防闪「还没有任务」空态 */}
            <Show
                when={taskStore.state.loaded}
                fallback={
                    <div class="skel-rows" aria-hidden="true">
                        <i />
                        <i />
                        <i />
                    </div>
                }
            >
                <div class="library-layout">
                    <Groups catalog={catalog} />
                    <TaskList tasks={catalog.visible()} catalog={catalog} />
                </div>
            </Show>
        </main>
    );
}
