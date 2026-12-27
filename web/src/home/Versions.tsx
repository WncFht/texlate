import { For } from "solid-js";
import type { TaskSnapshot } from "../api/client";
import Link from "../components/Link";
import { t } from "../i18n";
import { paperLabel } from "../library";

export default function Versions(props: {
    tasks: TaskSnapshot[];
    fresh: boolean;
    busy: boolean;
    setFresh(on: boolean): void;
}) {
    return (
        <section class="home-versions" aria-label={t.home.readableVersions}>
            <h2>
                {t.home.readableVersions} · {props.tasks.length}
            </h2>
            <p>{paperLabel(props.tasks[0])}</p>
            <div class="version-list">
                <For each={props.tasks}>
                    {(task) => (
                        <Link to={{ page: "reader", taskId: task.task_id }}>
                            <span>
                                <strong>
                                    {task.model || t.home.modelUnknown}
                                </strong>
                                <small>
                                    {[
                                        task.target_lang,
                                        task.arxiv_id,
                                        new Date(
                                            task.created_at < 1e12
                                                ? task.created_at * 1000
                                                : task.created_at,
                                        ).toLocaleString(),
                                    ]
                                        .filter(Boolean)
                                        .join(" · ")}
                                </small>
                            </span>
                            <span>
                                {task.status === "partial"
                                    ? t.home.partialRead
                                    : t.home.readNow}{" "}
                                →
                            </span>
                        </Link>
                    )}
                </For>
            </div>
            <label>
                <input
                    type="checkbox"
                    checked={props.fresh}
                    disabled={props.busy}
                    onChange={(e) => props.setFresh(e.currentTarget.checked)}
                />
                <strong>{t.home.freshVersion}</strong>
                <span>{t.home.freshHint}</span>
            </label>
        </section>
    );
}
