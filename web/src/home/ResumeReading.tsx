// ResumeReading —— 首页轻量「继续阅读」区：按 last_read_at 倒序展示最多 4 篇去重可读论文。

import { createMemo, For, Show } from "solid-js";
import { arxivBaseId, canonArxivKey } from "../arxivId";
import Icon from "../components/Icon";
import Link from "../components/Link";
import { t } from "../i18n";
import { canRead, groupPapers, paperLabel, primaryEdition } from "../library";
import { taskStore } from "../stores/tasks";

const MAX_ITEMS = 4;

export default function ResumeReading(props: { hidden?: boolean }) {
    const items = createMemo(() => {
        const readable = taskStore
            .tasks()
            .filter((row) => canRead(row) && (row.last_read_at ?? 0) > 0);
        const groups = [...groupPapers(readable).values()].map((group) =>
            primaryEdition(group),
        );
        return groups
            .sort((a, b) => (b.last_read_at ?? 0) - (a.last_read_at ?? 0))
            .slice(0, MAX_ITEMS);
    });

    const metaOf = (row: ReturnType<typeof items>[number]) => {
        const id = canonArxivKey(row.arxiv_id)
            ? arxivBaseId(row.arxiv_id)
            : (t.kind[row.kind] ?? row.kind);
        return [id, row.model].filter(Boolean).join(" · ");
    };

    return (
        <Show when={!props.hidden && items().length > 0}>
            <section class="home-resume" aria-label={t.home.resumeTitle}>
                <div class="home-resume-head">
                    <h2>{t.home.resumeTitle}</h2>
                    <Link class="home-resume-more" to={{ page: "tasks" }}>
                        {t.home.tasks}
                        <Icon name="chevronRight" size={14} />
                    </Link>
                </div>
                <div
                    class="home-resume-grid"
                    classList={{ "is-odd": items().length % 2 === 1 }}
                >
                    <For each={items()}>
                        {(row) => (
                            <Link
                                class="home-resume-card"
                                to={{ page: "reader", taskId: row.task_id }}
                            >
                                <span class="home-resume-title">
                                    {paperLabel(row)}
                                </span>
                                <span class="home-resume-meta">
                                    {metaOf(row)}
                                </span>
                            </Link>
                        )}
                    </For>
                </div>
            </section>
        </Show>
    );
}
