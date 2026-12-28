import { t } from "../i18n";
import { PALETTE_IDS, UI_PALETTES } from "../theme/catalog";
import {
    interfaceScheme,
    UI_THEME_IDS,
    uiPalette,
    uiTheme,
} from "../theme/preferences";
import PaletteGrid from "./PaletteGrid";
import PaperPicker from "./PaperPicker";
import Segmented from "./Segmented";

export default function Appearance() {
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
            <PaletteGrid
                name="interface"
                label={t.settings.palettes}
                preference={uiPalette}
                choices={PALETTE_IDS}
                caption={(id) => UI_PALETTES[id]}
            >
                {(id) => (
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
                )}
            </PaletteGrid>
            <div class="appearance-head paper-head">
                <h2>{t.reader.appearance}</h2>
                <span>{t.settings.appearanceHint}</span>
            </div>
            <PaperPicker />
            <small class="appearance-info">{t.settings.paletteHint}</small>
        </section>
    );
}
