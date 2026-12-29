import { createMemo, createSignal, For, Show } from "solid-js";
import type { LibraryPaper, LibrarySection, TaskSnapshot } from "../api/client";
import Dialog, { ConfirmDialog } from "../components/Dialog";
import Icon from "../components/Icon";
import Link from "../components/Link";
import { fmt, listJoin, t } from "../i18n";
import { canRead, paperLabel, searchText, searchWords } from "../library";
import { settingsStore } from "../stores/settings";
import type { LibraryController } from "./controller";

const w = t.workspace;

function findSections(sections: LibrarySection[], query: string) {
    const words = searchWords(query);
    return words.length
        ? sections.filter((s) => {
              const text = searchText(s.original + " " + s.title);
              return words.every((word) => text.includes(word));
          })
        : sections;
}

function SectionLink(props: {
    task: TaskSnapshot;
    section: LibrarySection;
    compact?: boolean;
}) {
    const s = () => props.section;
    const contents = () => (
        <>
            <span>{s().title}</span>
            <Show
                when={
                    !props.compact && s().original && s().original !== s().title
                }
            >
                <small>{s().original}</small>
            </Show>
        </>
    );
    return (
        <Show
            when={s().seq !== null && canRead(props.task)}
            fallback={
                <span class="no-jump" title={w.noJump}>
                    {contents()}
                </span>
            }
        >
            <Link
                to={{
                    page: "reader",
                    taskId: props.task.task_id,
                    seq: s().seq ?? undefined,
                }}
                title={s().original}
            >
                {contents()} <Icon name="chevronRight" size={14} />
            </Link>
        </Show>
    );
}

function ResearchIndex(props: {
    task: TaskSnapshot;
    paper: LibraryPaper;
    query: string;
    catalog: LibraryController;
    close: () => void;
}) {
    const [search, setSearch] = createSignal("");
    const [confirm, setConfirm] = createSignal(false);
    const [generating, setGenerating] = createSignal(false);
    const sections = createMemo(() =>
        findSections(props.paper.sections, search()),
    );
    const generate = async () => {
        setConfirm(false);
        setGenerating(true);
        try {
            await props.catalog.edit({
                action: "enrich",
                task_id: props.task.task_id,
            });
        } finally {
            setGenerating(false);
        }
    };
    return (
        <div class="research-index">
            <header>
                <strong>
                    <Icon name="list" size={18} />
                    {w.index}
                </strong>
                <button
                    type="button"
                    class="icon-action"
                    aria-label={t.home.cancel}
                    onClick={() => props.close()}
                >
                    <Icon name="close" size={20} />
                </button>
            </header>
            <div class="index-body">
                <h2>{paperLabel(props.task)}</h2>
                <Show when={props.paper.summary}>
                    <h3>{w.summary}</h3>
                    <p>{props.paper.summary}</p>
                </Show>
                <Show when={props.paper.abstract}>
                    <details class="index-abstract" open={!props.paper.summary}>
                        <summary>{w.abstract}</summary>
                        <p>{props.paper.abstract}</p>
                        <Show
                            when={
                                props.paper.abstract_original &&
                                props.paper.abstract_original !==
                                    props.paper.abstract
                            }
                        >
                            <p lang="en">{props.paper.abstract_original}</p>
                        </Show>
                    </details>
                </Show>
                <Show
                    when={!props.paper.abstract && !props.paper.sections.length}
                >
                    <p>{w.indexEmpty}</p>
                </Show>
                <div class="topic-labels" aria-label={w.keywords}>
                    <For each={props.paper.keywords}>
                        {(word) => <span>{word}</span>}
                    </For>
                </div>
                <Show
                    when={
                        !settingsStore.serverMode() &&
                        !!(
                            props.paper.abstract_original ||
                            props.paper.sections.length
                        )
                    }
                >
                    <button
                        type="button"
                        class="enrich-btn"
                        disabled={props.catalog.busy()}
                        onClick={() => setConfirm(true)}
                    >
                        <Icon name="sparkle" size={16} />
                        {generating()
                            ? w.generating
                            : props.paper.enriched
                              ? w.redo
                              : w.enrich}
                        <small>{settingsStore.routedModel()}</small>
                    </button>
                </Show>
                <Show when={props.paper.sections.length}>
                    <div class="section-tools">
                        <h3>
                            {w.toc} <small>{sections().length}</small>
                        </h3>
                        <input
                            type="search"
                            placeholder={w.findSection}
                            aria-label={w.findSection}
                            value={search()}
                            onInput={(e) => setSearch(e.currentTarget.value)}
                        />
                    </div>
                    <ol class="section-list">
                        <For
                            each={sections()}
                            fallback={<li>{w.noSection}</li>}
                        >
                            {(s) => (
                                <li data-level={search().trim() ? 1 : s.level}>
                                    <SectionLink
                                        section={s}
                                        task={props.task}
                                    />
                                </li>
                            )}
                        </For>
                    </ol>
                </Show>
            </div>
            <Show when={canRead(props.task)}>
                <footer>
                    <Link
                        to={{ page: "reader", taskId: props.task.task_id }}
                        class="btn-primary"
                    >
                        {w.read}
                    </Link>
                </footer>
            </Show>
            <ConfirmDialog
                open={confirm()}
                title={w.enrich}
                description={fmt(w.enrichConfirm, {
                    model: settingsStore.routedModel(),
                })}
                confirmLabel={w.enrich}
                onConfirm={() => void generate()}
                onCancel={() => setConfirm(false)}
            />
        </div>
    );
}

export default function PaperTools(props: {
    task: TaskSnapshot;
    query: string;
    catalog: LibraryController;
    onKeyword: (word: string) => void;
}) {
    const c = () => props.catalog;
    const [open, setOpen] = createSignal(false);
    const tid = () => props.task.task_id;
    const entry = () => c().paper(tid());
    const hits = createMemo(() =>
        props.query.trim()
            ? findSections(entry()?.sections ?? [], props.query).slice(0, 3)
            : [],
    );
    const move = async (id: string) => {
        if (id === "create") c().setEditor({ task: tid() });
        else
            await c().edit({
                action: "move",
                task_id: tid(),
                group_id: id || null,
            });
    };
    return (
        <Show when={entry()}>
            {(paper) => (
                <section class="paper-tools">
                    <Show when={paper().summary || paper().abstract}>
                        <p class="paper-excerpt">
                            {paper().summary || paper().abstract}
                        </p>
                    </Show>
                    <Show when={hits().length}>
                        <div class="index-hits">
                            <For each={hits()}>
                                {(s) => (
                                    <SectionLink
                                        task={props.task}
                                        section={s}
                                        compact
                                    />
                                )}
                            </For>
                        </div>
                    </Show>
                    <div class="paper-commands">
                        <label class="paper-group">
                            <Icon name="folder" size={15} />
                            <select
                                class="tx-select"
                                aria-label={w.move}
                                disabled={c().busy()}
                                onChange={(e) => {
                                    const id = e.currentTarget.value;
                                    e.currentTarget.value =
                                        paper().group_id ?? "";
                                    void move(id);
                                }}
                            >
                                <option value="" selected={!paper().group_id}>
                                    {w.unfiled}
                                </option>
                                {/* 更新译稿后保留同一组的原生选项，避免 WebKit 切回第一项。 */}
                                <For
                                    each={c()
                                        .groups()
                                        .map((g) => g.id)}
                                >
                                    {(id) => (
                                        <option
                                            value={id}
                                            selected={paper().group_id === id}
                                        >
                                            {c().groupName(id)}
                                        </option>
                                    )}
                                </For>
                                <option value="create">＋ {w.addGroup}</option>
                            </select>
                        </label>
                        <div class="topic-labels">
                            <For each={paper().keywords.slice(0, 3)}>
                                {(word) => (
                                    <button
                                        type="button"
                                        onClick={() => props.onKeyword(word)}
                                    >
                                        {word}
                                    </button>
                                )}
                            </For>
                        </div>
                        <Show
                            when={
                                paper().sections.length ||
                                paper().abstract ||
                                paper().summary
                            }
                        >
                            <button
                                type="button"
                                class="paper-open-index"
                                onClick={() => setOpen(true)}
                            >
                                <Icon name="list" size={16} />
                                {w.index}
                                <Show when={paper().sections.length}>
                                    <small>{paper().sections.length}</small>
                                </Show>
                            </button>
                        </Show>
                    </div>
                    <Show when={paper().suggestion}>
                        {(s) => (
                            <div class="suggest-group">
                                <Icon name="sparkle" size={16} />
                                <span>
                                    {w.suggest} <strong>{s().name}</strong>
                                    <small>
                                        {s().paper_count !== null
                                            ? fmt(w.matchCount, {
                                                  n: s().paper_count ?? 0,
                                              })
                                            : fmt(w.sharedTopics, {
                                                  topics: listJoin(
                                                      s().shared_topics,
                                                  ),
                                              })}
                                    </small>
                                </span>
                                <button
                                    type="button"
                                    disabled={c().busy()}
                                    onClick={() =>
                                        void c().edit({
                                            action: "dismiss",
                                            task_id: tid(),
                                        })
                                    }
                                >
                                    {w.skip}
                                </button>
                                <button
                                    class="accept"
                                    type="button"
                                    disabled={c().busy()}
                                    onClick={() =>
                                        void c().edit(
                                            s().group_id
                                                ? {
                                                      action: "move",
                                                      group_id: s().group_id,
                                                      task_id: tid(),
                                                  }
                                                : {
                                                      action: "create",
                                                      name: s().name,
                                                      task_id: tid(),
                                                  },
                                        )
                                    }
                                >
                                    {w.accept}
                                </button>
                            </div>
                        )}
                    </Show>
                    <Dialog
                        open={open()}
                        variant="drawer"
                        ariaLabel={w.index}
                        onClose={() => setOpen(false)}
                    >
                        <ResearchIndex
                            task={props.task}
                            paper={paper()}
                            query={props.query}
                            catalog={c()}
                            close={() => setOpen(false)}
                        />
                    </Dialog>
                </section>
            )}
        </Show>
    );
}
