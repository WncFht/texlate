// ActiveLine —— Home 进行中提示行：导航线索而非任务列表——一行字指路
// #/tasks；首个进行中任务挂标题与进度给上下文。

import { createMemo, Show } from "solid-js";
import { isTerminal } from "../api/client";
import Link from "../components/Link";
import { fmt, t } from "../i18n";
import { compareTasks, paperLabel } from "../library";
import { taskStore } from "../stores/tasks";

export default function ActiveLine() {
    /** 进行中任务（提示行）：优先在跑任务，其次排队任务；点行进 #/tasks */
    const activeTasks = createMemo(() =>
        taskStore.tasks().filter((x) => !isTerminal(x.status)),
    );
    const firstActive = createMemo(() => {
        const list = activeTasks();
        return list.length
            ? list.reduce((best, cur) =>
                  compareTasks(cur, best) < 0 ? cur : best,
              )
            : undefined;
    });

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
                        <span class="home-active-first">
                            {paperLabel(fa())}
                            <Show when={fa().progress > 0}>
                                {" "}
                                {fa().progress}%
                            </Show>
                        </span>
                    )}
                </Show>
                <span class="home-active-more">{t.home.activeMore} →</span>
            </Link>
        </Show>
    );
}
