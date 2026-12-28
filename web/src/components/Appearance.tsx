import { createMemo, For, Show } from "solid-js";
import { t } from "../i18n";
import { currentPdfTheme, readerPalette } from "../theme/palette";
import {
    interfaceScheme,
    PALETTE_IDS,
    UI_THEME_IDS,
    uiPalette,
    uiTheme,
} from "../theme/preferences";
import PaperThemeSelect from "./PaperThemeSelect";
import Segmented from "./Segmented";

const sources = {
    classic: { name: t.settings.classic, url: "" },
    primer: {
        name: "GitHub Primer",
        url: "https://primer.style/product/primitives/color/",
    },
    radix: { name: "Radix Grass", url: "https://www.radix-ui.com/colors" },
    flexoki: { name: "Flexoki", url: "https://stephango.com/flexoki" },
    cat: { name: "Catppuccin", url: "https://catppuccin.com/palette/" },
    rose: { name: "Rosé Pine", url: "https://rosepinetheme.com/palette/" },
};

export default function Appearance() {
    const current = () => sources[uiPalette.get()];
    const paper = createMemo(() => readerPalette(currentPdfTheme()));
    return (
        <section
            class="settings-local appearance"
            aria-label={t.settings.palettes}
        >
            <div class="appearance-head">
                <h2>{t.settings.palettes}</h2>
                <Segmented
                    ariaLabel={t.settings.appearance}
                    options={UI_THEME_IDS.map((value) => ({
                        value,
                        label: t.settings.schemes[value],
                    }))}
                    value={uiTheme.get()}
                    onChange={uiTheme.set}
                />
            </div>
            <div
                class="palette-options"
                role="radiogroup"
                aria-label={t.settings.palettes}
            >
                <For each={PALETTE_IDS}>
                    {(id) => (
                        <label class="palette-option">
                            <input
                                type="radio"
                                name="interface-palette"
                                value={id}
                                checked={uiPalette.get() === id}
                                onChange={() => uiPalette.set(id)}
                            />
                            <span
                                class="palette-sample"
                                aria-hidden="true"
                                data-palette={id}
                                data-theme={interfaceScheme()}
                            >
                                <span class="palette-sheet">
                                    <strong>Aa</strong>
                                    <span class="palette-copy">
                                        <i />
                                        <i />
                                        <i />
                                    </span>
                                </span>
                                <span class="palette-inks">
                                    <i />
                                    <i />
                                    <i />
                                    <i />
                                </span>
                            </span>
                            <span class="palette-caption">
                                {sources[id].name}
                            </span>
                        </label>
                    )}
                </For>
            </div>
            <div class="appearance-info">
                <span>{t.settings.paletteHint}</span>
                <Show when={current().url}>
                    <a href={current().url} target="_blank" rel="noreferrer">
                        {current().name} · {t.settings.paletteSource} ↗
                    </a>
                </Show>
            </div>
            <div class="appearance-paper">
                <span
                    class="paper-sample"
                    style={paper().style}
                    aria-hidden="true"
                >
                    A译
                </span>
                <span>
                    <strong>{t.reader.appearance}</strong>
                    <small>{t.settings.appearanceHint}</small>
                </span>
                <PaperThemeSelect />
            </div>
        </section>
    );
}
