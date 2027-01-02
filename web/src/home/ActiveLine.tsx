// ActiveLine —— Home 进行中提示行：导航线索而非任务列表——一行字指路
// #/tasks；首个进行中任务挂琥珀脉动圆点、标题与等宽进度。

import { createMemo, Show } from "solid-js";
import { isTerminal } from "../api/client";
import Icon from "../components/Icon";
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
                <span class="home-active-dot" aria-hidden="true" />
                <span class="home-active-count">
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
                                {paperLabel(fa())}
                            </span>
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
