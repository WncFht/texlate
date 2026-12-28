import { For, type JSX } from "solid-js";
import { t } from "../i18n";
import { PAPER_LABEL } from "../theme/palette";
import {
    PAPER_THEME_IDS,
    paperTheme,
    type PaperThemeChoice,
} from "../theme/preferences";

export default function PaperThemeSelect(props: {
    inMenu?: boolean;
    onKeyDown?: JSX.EventHandler<HTMLSelectElement, KeyboardEvent>;
}) {
    return (
        <select
            class="tx-select paper-choice"
            classList={{ "tb-select": props.inMenu }}
            role={props.inMenu ? "menuitem" : undefined}
            tabIndex={props.inMenu ? -1 : undefined}
            aria-label={t.reader.appearance}
            onKeyDown={(event) => props.onKeyDown?.(event)}
            value={paperTheme.get()}
            onChange={(e) =>
                paperTheme.set(e.currentTarget.value as PaperThemeChoice)
            }
        >
            <For each={PAPER_THEME_IDS}>
                {(id) => <option value={id}>{PAPER_LABEL[id]}</option>}
            </For>
        </select>
    );
}
