import { config } from "../../package.json";

export { initLocale, t };

interface Pattern {
  value: string | null;
  attributes: Array<{
    name: string;
    value: string;
  }> | null;
}

/** Initialize Fluent locale bundle (`${addonRef}-addon.ftl`). */
function initLocale(): void {
  const l10n = new (
    typeof Localization === "undefined"
      ? ztoolkit.getGlobal("Localization")
      : Localization
  )([`${config.addonRef}-addon.ftl`], true);
  addon.data.locale = {
    current: l10n,
  };
}

/** Format a programmatic Fluent string from `${addonRef}-addon.ftl`. */
function t(id: string, args?: Record<string, unknown>): string {
  const prefixed = `${config.addonRef}-${id}`;
  const loc =
    typeof addon !== "undefined" ? addon?.data?.locale?.current : undefined;
  const pattern = loc?.formatMessagesSync([
    { id: prefixed, args: args ?? {} },
  ])[0] as Pattern | undefined;
  return pattern?.value || prefixed;
}
