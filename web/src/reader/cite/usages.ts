/**
 * 引用反查（Find Usages）公共类型与索引导出。
 * 原 attachUsages 控制器已合并进 HtmlPane 单一 attachHoverCard。
 */

export { cardPlacement, type CardPlacement } from "../cards/PopoverCard";
export * from "./usagesIndex";

export interface UsagesSource {
    forEl(el: Element | null): import("./usagesIndex").UsageEntry | undefined;
    forId(id: string): import("./usagesIndex").UsageEntry | undefined;
}
