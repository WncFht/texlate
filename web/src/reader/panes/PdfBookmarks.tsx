import { createSignal, For, onCleanup, onMount, Show, untrack } from "solid-js";
import { fmt, t } from "../../i18n";
import type { PdfSession } from "../pdf/pdfSession";

/** 仅在书签侧栏打开时读取。PDF 地址已包含任务、原文或译文文件名和发布版本。 */
export default function PdfBookmarks(props: { session: PdfSession }) {
    const key = "texlate.reader.bookmarks:" + untrack(() => props.session.url);
    const [pages, setPages] = createSignal<number[]>([]);
    const [failed, setFailed] = createSignal(false);
    const current = () => props.session.pageNumber();
    const marked = () => pages().includes(current());

    const read = () => {
        try {
            setPages(JSON.parse(localStorage.getItem(key) ?? "[]"));
            setFailed(false);
        } catch {
            setFailed(true);
        }
    };
    onMount(() => {
        read();
        const sync = (event: StorageEvent) => {
            if (event.key === key || event.key === null) read();
        };
        window.addEventListener("storage", sync);
        onCleanup(() => window.removeEventListener("storage", sync));
    });

    const toggle = () => {
        const next = marked()
            ? pages().filter((n) => n !== current())
            : [...pages(), current()].sort((a, b) => a - b);
        try {
            if (next.length) localStorage.setItem(key, JSON.stringify(next));
            else localStorage.removeItem(key);
            setPages(next);
            setFailed(false);
        } catch {
            setFailed(true);
        }
    };

    return (
        <div class="side-fill side-body side-bookmarks">
            <button
                type="button"
                class="btn-ghost bookmark-toggle"
                disabled={!props.session.loaded()}
                onClick={toggle}
            >
                {fmt(marked() ? t.pane.removeBookmark : t.pane.addBookmark, {
                    n: current(),
                })}
            </button>
            <Show when={failed()}>
                <p class="form-error" role="alert">
                    {t.pane.bookmarkError}
                </p>
            </Show>
            <ul class="att-list" aria-label={t.pane.bookmarks}>
                <For each={pages()}>
                    {(n) => (
                        <li>
                            <button
                                type="button"
                                class="att-item"
                                aria-current={
                                    current() === n ? "page" : undefined
                                }
                                disabled={!props.session.loaded()}
                                onClick={() => props.session.gotoPage(n)}
                            >
                                {fmt(t.pane.bookmarkPage, { n })}
                            </button>
                        </li>
                    )}
                </For>
            </ul>
            <p class="side-empty muted">{t.pane.bookmarkHint}</p>
        </div>
    );
}
