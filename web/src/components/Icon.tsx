// Icon —— 统一极简线性 SVG 图标集（14–16px，currentColor，零 emoji 跨平台漂移）。

import type { JSX } from "solid-js";

export type IconName =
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
    | "external"
    | "sun"
    | "moon"
    | "upload";

export interface IconProps {
    name: IconName;
    size?: number;
    class?: string;
}

const renderPaths = (name: IconName): JSX.Element => {
    switch (name) {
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
        case "sun":
            return (
                <>
                    <circle cx="12" cy="12" r="4" />
                    <line x1="12" y1="2" x2="12" y2="4" />
                    <line x1="12" y1="20" x2="12" y2="22" />
                    <line x1="4.93" y1="4.93" x2="6.34" y2="6.34" />
                    <line x1="17.66" y1="17.66" x2="19.07" y2="19.07" />
                    <line x1="2" y1="12" x2="4" y2="12" />
                    <line x1="20" y1="12" x2="22" y2="12" />
                    <line x1="4.93" y1="19.07" x2="6.34" y2="17.66" />
                    <line x1="17.66" y1="6.34" x2="19.07" y2="4.93" />
                </>
            );
        case "moon":
            return <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79Z" />;
        case "upload":
            return (
                <>
                    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                    <polyline points="17 8 12 3 7 8" />
                    <line x1="12" y1="3" x2="12" y2="15" />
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
