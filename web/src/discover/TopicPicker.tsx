import { createMemo, createSignal, For, Show } from "solid-js";
import type { DiscoverCategory, DiscoverTopic } from "../api/client";
import Dialog from "../components/Dialog";
import Icon from "../components/Icon";
import { fmt, t } from "../i18n";
import { topicLabel } from "./topicLabels";

const w = t.topics;
const savedKey = "texlate.followed-topics";
function readSaved(): string[] {
    try {
        return JSON.parse(localStorage.getItem(savedKey) ?? "[]");
    } catch {
        return [];
    }
}
const [pins, setPins] = createSignal(readSaved());
export const [selectedTopics, setSelectedTopics] = createSignal<string[]>([]);
const csAiTopics = ["Computer Science", "stat.ML"];
const shortcuts: Record<string, string> = {
    "cs.CL": "LLM / NLP",
    "vision-language-models": "VLM",
    agents: "Agent",
};
const quick = [
    "cs.CL",
    "vision-language-models",
    "agents",
    "inference-optimization",
    "reinforcement-learning",
    "video-understanding",
];
export function catalogMap(categories: DiscoverCategory[]) {
    return new Map(
        categories
            .flatMap((c) => [...c.subcategories, ...c.custom_categories])
            .map((t) => [t.value, t]),
    );
}
export function displayName(map: Map<string, DiscoverTopic>, key: string) {
    const topic = map.get(key);
    return topic ? topicLabel(topic) : key;
}
function toggle(a: string[], k: string) {
    return a.includes(k) ? a.filter((v) => v !== k) : [...a, k];
}

export default function TopicPicker(props: {
    categories: DiscoverCategory[];
    onPick: (keys: string[]) => void;
    personalized: boolean;
    canPersonalize: boolean;
    onPersonal: () => void;
    failed: boolean;
    retry: () => void;
}) {
    const [open, setOpen] = createSignal(false);
    const [query, setQuery] = createSignal("");
    const [draft, setDraft] = createSignal<string[]>([]);
    const [stars, setStars] = createSignal<string[]>([]);
    const map = createMemo(() => catalogMap(props.categories));
    const label = (id: string) => displayName(map(), id);
    const pinned = createMemo(() => pins().filter((v) => map().has(v)));
    const hot = createMemo(() =>
        [...new Set([...pinned(), ...quick])]
            .filter((v) => map().has(v))
            .slice(0, 7),
    );
    // CS / AI 是整个范围，打开细分目录时不把它当作两个已选主题。
    const csAi = () => selectedTopics().includes("Computer Science");
    const details = () => (csAi() ? [] : selectedTopics());
    const show = () => {
        setQuery("");
        setDraft(details());
        setStars(pinned());
        setOpen(true);
    };
    const apply = () => {
        setPins(stars());
        try {
            localStorage.setItem(savedKey, JSON.stringify(stars()));
        } catch {
            /* 当前窗口仍可用 */
        }
        if (draft().length || details().length) props.onPick(draft());
        setOpen(false);
    };
    const matches = (topic: DiscoverTopic) => {
        const text = [
            topic.value,
            topic.label.replaceAll("-", " "),
            topicLabel(topic),
            shortcuts[topic.value] ?? "",
        ]
            .join(" ")
            .toLowerCase();
        return query()
            .trim()
            .toLowerCase()
            .replaceAll("-", " ")
            .split(/\s+/)
            .every((word) => text.includes(word));
    };
    const groups = createMemo(() =>
        [
            {
                label: w.areas,
                topics: props.categories
                    .flatMap((c) => c.subcategories)
                    .filter(matches),
            },
            {
                label: w.focus,
                topics: props.categories
                    .flatMap((c) => c.custom_categories)
                    .filter(matches),
            },
        ].filter((g) => g.topics.length),
    );
    const single = (k: string) =>
        !props.personalized &&
        selectedTopics().length === 1 &&
        selectedTopics()[0] === k;
    return (
        <>
            <div class="discover-topics">
                <div class="topic-shortcuts">
                    <button
                        type="button"
                        aria-pressed={
                            !props.personalized && !selectedTopics().length
                        }
                        onClick={() => props.onPick([])}
                    >
                        {w.scope}
                    </button>
                    <button
                        type="button"
                        aria-pressed={!props.personalized && csAi()}
                        onClick={() => props.onPick(csAi() ? [] : csAiTopics)}
                    >
                        {w.csAi}
                    </button>
                    <Show when={props.canPersonalize}>
                        <button
                            type="button"
                            aria-pressed={props.personalized}
                            onClick={() => props.onPersonal()}
                        >
                            <Icon name="sparkle" size={15} />
                            {w.forYou}
                        </button>
                    </Show>
                    <For each={hot()}>
                        {(key) => (
                            <button
                                type="button"
                                aria-pressed={single(key)}
                                title={label(key)}
                                onClick={() =>
                                    props.onPick(single(key) ? [] : [key])
                                }
                            >
                                <Show when={pins().includes(key)}>
                                    <Icon name="star" size={13} />
                                </Show>
                                {shortcuts[key] ?? label(key)}
                            </button>
                        )}
                    </For>
                </div>
                <Show
                    when={!props.failed}
                    fallback={
                        <button type="button" onClick={() => props.retry()}>
                            {w.topicsFailed} · {t.discover.retry}
                        </button>
                    }
                >
                    <button
                        class="topics-open"
                        type="button"
                        disabled={!props.categories.length}
                        onClick={show}
                    >
                        <Icon name="grid" size={16} />
                        {w.choose}
                    </button>
                </Show>
            </div>
            <Show
                when={
                    details().length > 1 ||
                    details().some((k) => !hot().includes(k))
                }
            >
                <div class="selected-topics">
                    <For each={details()}>
                        {(v) => (
                            <button
                                type="button"
                                onClick={() =>
                                    props.onPick(toggle(details(), v))
                                }
                            >
                                {label(v)}
                                <Icon name="close" size={14} />
                            </button>
                        )}
                    </For>
                    <button type="button" onClick={() => props.onPick([])}>
                        {w.reset}
                    </button>
                </div>
            </Show>
            <Dialog
                open={open()}
                ariaLabel={w.catalog}
                onClose={() => setOpen(false)}
            >
                <div class="topics-modal">
                    <header>
                        <div>
                            <h2>{w.catalog}</h2>
                            <p>{w.multi}</p>
                        </div>
                        <button
                            type="button"
                            class="icon-action"
                            aria-label={t.workspace.cancel}
                            onClick={() => setOpen(false)}
                        >
                            <Icon name="close" size={18} />
                        </button>
                    </header>
                    <label class="topic-search">
                        <Icon name="search" size={17} />
                        <input
                            type="search"
                            value={query()}
                            aria-label={w.find}
                            placeholder={w.find}
                            onInput={(e) => setQuery(e.currentTarget.value)}
                        />
                    </label>
                    <Show when={stars().length}>
                        <div class="favorite-topics">
                            <strong>{w.favorites}</strong>
                            <For each={stars()}>
                                {(id) => (
                                    <button
                                        type="button"
                                        aria-pressed={draft().includes(id)}
                                        onClick={() =>
                                            setDraft(toggle(draft(), id))
                                        }
                                    >
                                        {label(id)}
                                    </button>
                                )}
                            </For>
                        </div>
                    </Show>
                    <div class="topic-options">
                        <For each={groups()} fallback={<p>{w.noTopic}</p>}>
                            {(group) => (
                                <section>
                                    <h3>
                                        {group.label}{" "}
                                        <small>{group.topics.length}</small>
                                    </h3>
                                    <div class="topic-grid">
                                        <For each={group.topics}>
                                            {(topic) => (
                                                <div class="topic-option">
                                                    <label>
                                                        <input
                                                            type="checkbox"
                                                            checked={draft().includes(
                                                                topic.value,
                                                            )}
                                                            onChange={() =>
                                                                setDraft(
                                                                    toggle(
                                                                        draft(),
                                                                        topic.value,
                                                                    ),
                                                                )
                                                            }
                                                        />
                                                        <span>
                                                            {topicLabel(topic)}
                                                            <small>
                                                                {topic.value}
                                                            </small>
                                                        </span>
                                                    </label>
                                                    <button
                                                        type="button"
                                                        class="icon-action"
                                                        aria-label={
                                                            (stars().includes(
                                                                topic.value,
                                                            )
                                                                ? w.unpin
                                                                : w.pin) +
                                                            " " +
                                                            topicLabel(topic)
                                                        }
                                                        aria-pressed={stars().includes(
                                                            topic.value,
                                                        )}
                                                        title={
                                                            stars().includes(
                                                                topic.value,
                                                            )
                                                                ? w.unpin
                                                                : w.pin
                                                        }
                                                        onClick={() =>
                                                            setStars(
                                                                toggle(
                                                                    stars(),
                                                                    topic.value,
                                                                ),
                                                            )
                                                        }
                                                    >
                                                        <Icon
                                                            name="star"
                                                            size={16}
                                                        />
                                                    </button>
                                                </div>
                                            )}
                                        </For>
                                    </div>
                                </section>
                            )}
                        </For>
                    </div>
                    <footer>
                        <span>{fmt(w.selected, { n: draft().length })}</span>
                        <button
                            class="btn-ghost"
                            type="button"
                            onClick={() => setDraft([])}
                            disabled={!draft().length}
                        >
                            {w.reset}
                        </button>
                        <button
                            class="btn-primary"
                            type="button"
                            onClick={apply}
                        >
                            {w.apply}
                        </button>
                    </footer>
                </div>
            </Dialog>
        </>
    );
}
