import { For, type JSX } from "solid-js";
import "../styles/appearance.css";

export default function PaletteGrid<T extends string>(props: {
    name: string;
    label: string;
    choices: readonly T[];
    preference: { get(): T; set(value: T): void };
    caption(id: T): string;
    children(id: T): JSX.Element;
}) {
    return (
        <div
            class={`palette-options ${props.name}-options`}
            role="radiogroup"
            aria-label={props.label}
        >
            <For each={props.choices}>
                {(id) => (
                    <label class="palette-option">
                        <input
                            type="radio"
                            name={`${props.name}-palette`}
                            value={id}
                            checked={props.preference.get() === id}
                            onChange={() => props.preference.set(id)}
                        />
                        {props.children(id)}
                        <span class="palette-caption">{props.caption(id)}</span>
                    </label>
                )}
            </For>
        </div>
    );
}
