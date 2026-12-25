// reader 唯一对外入口：pages/Reader.tsx 懒加载此边界。
export { default as ReaderShell, type ReaderShellProps } from "./ReaderShell";
export { default } from "./ReaderShell";
export { revKeyOf, type AnyHandle } from "./state/readerStore";
export type { Mode, DownloadItem } from "./chrome/Toolbar";
export type { DocId, Pos, Alignment } from "./logic/alignment";
