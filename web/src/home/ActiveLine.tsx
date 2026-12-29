// ActiveLine —— Home 进行中提示行：导航线索而非任务列表——一行字指路
// #/tasks；首个进行中任务挂标题与进度给上下文。

import { createMemo, Show } from "solid-js";
import { isTerminal } from "../api/client";
import Icon from "../components/Icon";
import Link from "../components/Link";
import { fmt, t } from "../i18n";
import { taskStore } from "../stores/tasks";

export default function ActiveLine() {
    /** 进行中任务（提示行）：首个挂标题给上下文，点行进 #/tasks */
    const activeTasks = createMemo(() =>
        taskStore.state.tasks.filter((x) => !isTerminal(x.status)),
    );
    const firstActive = () =>
        activeTasks().find((task) => task.status !== "queued") ??
        activeTasks().at(-1);

    return (
        <Show when={activeTasks().length > 0}>
            <Link class="home-active" to={{ page: "tasks" }}>
                <span>
                    {fmt(
                        activeTasks().length === 1
                            ? t.home.activeLineOne
                            : t.home.activeLine,
                        { n: activeTasks().length },
                    )}
                </span>
                <Show when={firstActive()}>
                    {(fa) => (
                        <>
                            <span class="home-active-first">
                                {fa().title || fa().arxiv_id || fa().task_id}
                            </span>
                            {/* 百分比独立成格：长标题省略时进度不被一起截掉 */}
                            <Show when={fa().progress > 0}>
                                <span class="home-active-pct">
                                    {fa().progress}%
                                </span>
                            </Show>
                        </>
                    )}
                </Show>
                <span class="home-active-more">
                    {t.home.activeMore}
                    <Icon name="chevronRight" size={14} />
                </span>
            </Link>
        </Show>
    );
}
