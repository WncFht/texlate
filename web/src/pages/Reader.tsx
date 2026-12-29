// Reader 懒加载路由入口（样式与阅读器主体在 reader/ 边界内隔离）。
import "../styles/reader-bundle.css";
import ReaderShell, { preloadPdfPane } from "../reader/ReaderShell";

// 路由块到达即并行预取 PdfPane，消除等待 ReaderShell.onMount 的串行瀑布
void preloadPdfPane().catch(() => {});

export default ReaderShell;
