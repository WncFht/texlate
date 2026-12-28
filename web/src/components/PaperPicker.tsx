import { t } from "../i18n";
import { PAPER_THEME_IDS, paperName } from "../theme/catalog";
import { readerPalette, resolvePaper } from "../theme/palette";
import { paperTheme } from "../theme/preferences";
import PaletteGrid from "./PaletteGrid";

export default function PaperPicker() {
    return (
        <PaletteGrid
            name="paper"
            label={t.reader.appearance}
            preference={paperTheme}
            choices={PAPER_THEME_IDS}
            caption={paperName}
        >
            {(id) => (
                <span
                    class="paper-preview"
                    aria-hidden="true"
                    style={readerPalette(resolvePaper(id)).style}
                >
                    <strong>Aa 译</strong>
                    <i>∑ x²</i>
                </span>
            )}
        </PaletteGrid>
    );
}
