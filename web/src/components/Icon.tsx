// Icon —— 统一极简线性 SVG 图标集（14–16px，currentColor，零 emoji 跨平台漂移）。

import type { JSX } from "solid-js";

export type IconName =
    | "star"
    | "sun"
    | "moon"
    | "folder"
    | "plus"
    | "link"
    | "agent"
    | "language"
    | "sparkle"
    | "upload"
    | "tune"
    | "power"
    | "cancel"
    | "settings"
    | "retry"
    | "download"
    | "slim"
    | "close"
    | "trash"
    | "info"
    | "edit"
    | "highlight"
    | "chevronUp"
    | "chevronDown"
    | "chevronLeft"
    | "chevronRight"
    | "arrowUp"
    | "arrowDown"
    | "arrowLeft"
    | "sync"
    | "swap"
    | "share"
    | "moreHorizontal"
    | "help"
    | "bookRefs"
    | "grid"
    | "list"
    | "paperclip"
    | "search"
    | "external";

export interface IconProps {
    name: IconName;
    size?: number;
    class?: string;
}

const renderPaths = (name: IconName): JSX.Element => {
    switch (name) {
        case "star":
            return (
                <path d="m12 2 3.1 6.4 7 .95-5.1 5 1.2 7L12 18l-6.2 3.35 1.2-7-5.1-5 7-.95Z" />
            );
        case "sun":
            return (
                <>
                    <circle cx="12" cy="12" r="4" />
                    <path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4m11.2 11.2L19 19M5 19l1.4-1.4M17.6 6.4L19 5" />
                </>
            );
        case "moon":
            return (
                <path d="M21 13.4A9.1 9.1 0 0 1 10.6 3 9.2 9.2 0 1 0 21 13.4Z" />
            );
        case "folder":
            return (
                <path d="M3 8V5a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8h18" />
            );
        case "plus":
            return <path d="M5 12h14M12 5v14" />;
        case "link":
            return (
                <path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7.1-7.1l-1.7 1.7M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7.1 7.1l1.7-1.7" />
            );
        case "agent":
            return (
                <>
                    <rect x="4" y="6" width="16" height="14" rx="4" />
                    <path d="M12 2v4m-4 6v2m8-2v2M2 11v4m20-4v4" />
                </>
            );
        case "language":
            return (
                <path d="M2 5h12M8 2v3m3 0C10 11 6 15 2 17m3-9q2 5 6 7m0 6 5-12h1l5 12m-9-4h7" />
            );
        case "sparkle":
            return (
                <path d="M10 3q.6 8.3 8 9-7.4.7-8 9-.7-8.3-8-9 7.3-.7 8-9Zm9-1v6m-3-3h6" />
            );
        case "upload":
            return (
                <path d="M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4M12 3v12m-5-7 5-5 5 5" />
            );
        case "tune":
            return (
                <>
                    <path d="M3 7h3m5 0h10M3 17h10m5 0h3" />
                    <circle cx="8.5" cy="7" r="2.5" />
                    <circle cx="15.5" cy="17" r="2.5" />
                </>
            );
        case "power":
        case "cancel":
            return (
                <>
                    <path d="M12 2v10" />
                    <path d="M18.4 6.6a9 9 0 1 1-12.77.04" />
                </>
            );
        case "settings":
            return (
                <>
                    <circle cx="12" cy="12" r="3" />
                    <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h.01a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z" />
                </>
            );
        case "retry":
            return (
                <>
                    <path d="M21 12a9 9 0 1 1-2.64-6.36" />
                    <path d="M21 3v6h-6" />
                </>
            );
        case "download":
            return (
                <>
                    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                    <polyline points="7 10 12 15 17 10" />
                    <line x1="12" y1="15" x2="12" y2="3" />
                </>
            );
        case "slim":
            return (
                <>
                    <path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3L12 3Z" />
                </>
            );
        case "close":
            return (
                <>
                    <line x1="18" y1="6" x2="6" y2="18" />
                    <line x1="6" y1="6" x2="18" y2="18" />
                </>
            );
        case "trash":
            return (
                <>
                    <path d="M3 6h18" />
                    <path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
                    <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />
                </>
            );
        case "info":
            return (
                <>
                    <circle cx="12" cy="12" r="10" />
                    <line x1="12" y1="16" x2="12" y2="12" />
                    <line x1="12" y1="8" x2="12.01" y2="8" />
                </>
            );
        case "edit":
        case "highlight":
            return (
                <>
                    <path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z" />
                </>
            );
        case "chevronUp":
            return <polyline points="18 15 12 9 6 15" />;
        case "chevronDown":
            return <polyline points="6 9 12 15 18 9" />;
        case "chevronLeft":
            return <polyline points="15 18 9 12 15 6" />;
        case "chevronRight":
            return <polyline points="9 18 15 12 9 6" />;
        case "arrowUp":
            return (
                <>
                    <line x1="12" y1="19" x2="12" y2="5" />
                    <polyline points="5 12 12 5 19 12" />
                </>
            );
        case "arrowDown":
            return (
                <>
                    <line x1="12" y1="5" x2="12" y2="19" />
                    <polyline points="19 12 12 19 5 12" />
                </>
            );
        case "arrowLeft":
            return (
                <>
                    <line x1="19" y1="12" x2="5" y2="12" />
                    <polyline points="12 19 5 12 12 5" />
                </>
            );
        case "sync":
            return (
                <>
                    <path d="M7 20V4" />
                    <polyline points="3 8 7 4 11 8" />
                    <path d="M17 4v16" />
                    <polyline points="13 16 17 20 21 16" />
                </>
            );
        case "swap":
            return (
                <>
                    <path d="M4 7h16" />
                    <polyline points="16 3 20 7 16 11" />
                    <path d="M20 17H4" />
                    <polyline points="8 13 4 17 8 21" />
                </>
            );
        case "share":
            return (
                <>
                    <path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8" />
                    <polyline points="16 6 12 2 8 6" />
                    <line x1="12" y1="2" x2="12" y2="15" />
                </>
            );
        case "moreHorizontal":
            return (
                <>
                    <circle cx="5" cy="12" r="1.25" fill="currentColor" />
                    <circle cx="12" cy="12" r="1.25" fill="currentColor" />
                    <circle cx="19" cy="12" r="1.25" fill="currentColor" />
                </>
            );
        case "help":
            return (
                <>
                    <circle cx="12" cy="12" r="10" />
                    <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
                    <line x1="12" y1="17" x2="12.01" y2="17" />
                </>
            );
        case "bookRefs":
            return (
                <>
                    <path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20" />
                    <line x1="8" y1="7" x2="16" y2="7" />
                    <line x1="8" y1="11" x2="13" y2="11" />
                </>
            );
        case "grid":
            return (
                <>
                    <rect x="3" y="3" width="7" height="7" rx="1" />
                    <rect x="14" y="3" width="7" height="7" rx="1" />
                    <rect x="14" y="14" width="7" height="7" rx="1" />
                    <rect x="3" y="14" width="7" height="7" rx="1" />
                </>
            );
        case "list":
            return (
                <>
                    <line x1="8" y1="6" x2="21" y2="6" />
                    <line x1="8" y1="12" x2="21" y2="12" />
                    <line x1="8" y1="18" x2="21" y2="18" />
                    <line x1="3" y1="6" x2="3.01" y2="6" />
                    <line x1="3" y1="12" x2="3.01" y2="12" />
                    <line x1="3" y1="18" x2="3.01" y2="18" />
                </>
            );
        case "paperclip":
            return (
                <path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48" />
            );
        case "search":
            return (
                <>
                    <circle cx="11" cy="11" r="8" />
                    <line x1="21" y1="21" x2="16.65" y2="16.65" />
                </>
            );
        case "external":
            return (
                <>
                    <path d="M15 3h6v6" />
                    <path d="M10 14 21 3" />
                    <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
                </>
            );
    }
};

export default function Icon(props: IconProps) {
    const size = () => props.size ?? 14;
    return (
        <svg
            class={props.class ? `tx-icon ${props.class}` : "tx-icon"}
            viewBox="0 0 24 24"
            width={size()}
            height={size()}
            fill="none"
            stroke="currentColor"
            stroke-width="1.75"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
        >
            {renderPaths(props.name)}
        </svg>
    );
}
