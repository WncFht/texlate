// Link —— 统一 hash 导航链接：左键无修饰键拦截并走 router.navigate（对同步自卸载免疫），
// 保留中键 / Ctrl / Cmd / Shift / Alt / 右键复制链接的原生 <a> 行为。

import type { JSX } from "solid-js";
import { splitProps } from "solid-js";
import { hrefOf, navigate, type Route } from "../router";

export interface LinkProps extends Omit<
    JSX.AnchorHTMLAttributes<HTMLAnchorElement>,
    "href"
> {
    to: Route | string;
    replace?: boolean;
    onNavigate?: () => void;
    stopPropagation?: boolean;
}

export default function Link(props: LinkProps) {
    const [local, rest] = splitProps(props, [
        "to",
        "replace",
        "onNavigate",
        "stopPropagation",
        "onClick",
    ]);
    const href = () =>
        typeof local.to === "string" ? local.to : hrefOf(local.to);
    return (
        <a
            {...rest}
            href={href()}
            onClick={(e) => {
                if (typeof local.onClick === "function") local.onClick(e);
                if (local.stopPropagation) e.stopPropagation();
                if (
                    e.defaultPrevented ||
                    e.metaKey ||
                    e.ctrlKey ||
                    e.shiftKey ||
                    e.altKey ||
                    e.button !== 0
                ) {
                    return;
                }
                e.preventDefault();
                navigate(href(), { replace: local.replace });
                local.onNavigate?.();
            }}
        />
    );
}
