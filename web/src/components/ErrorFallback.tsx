// ErrorFallback —— 应用级与路由级共用的 ErrorBoundary 兜底视图。
// 订阅 router.navSeq，任意导航（含同 hash 点击与浏览器前进/后退）均立即复位。

import { createEffect, on } from "solid-js";
import { navSeq } from "../router";
import { t } from "../i18n";
import Link from "./Link";

export default function ErrorFallback(props: {
    err: unknown;
    reset: () => void;
}) {
    createEffect(
        on(
            navSeq,
            () => {
                props.reset();
            },
            { defer: true },
        ),
    );
    return (
        <main class="reader-fatal">
            <p>
                {props.err instanceof Error
                    ? props.err.message
                    : String(props.err)}
            </p>
            <Link
                class="btn-ghost"
                to={{ page: "home" }}
                onNavigate={props.reset}
            >
                ← {t.reader.back}
            </Link>
        </main>
    );
}
