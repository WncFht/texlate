import { ErrorBoundary, onCleanup, onMount } from "solid-js";
import { render } from "solid-js/web";
import App from "./App";
import { t } from "./i18n";
import "./styles/app.css";

document.title = `${t.appName} — ${t.tagline}`;

function RootErrorFallback(props: { err: unknown; reset: () => void }) {
    // 监听 hashchange 自动复位，保证浏览器后退/前进可立即脱离错误页
    onMount(() => {
        const onHash = () => props.reset();
        window.addEventListener("hashchange", onHash);
        onCleanup(() => window.removeEventListener("hashchange", onHash));
    });
    return (
        <main class="reader-fatal">
            <p>
                {props.err instanceof Error
                    ? props.err.message
                    : String(props.err)}
            </p>
            <a
                class="btn-ghost"
                href="#/"
                onClick={(e) => {
                    e.preventDefault();
                    window.location.hash = "#/";
                    props.reset();
                }}
            >
                ← {t.reader.back}
            </a>
        </main>
    );
}

render(
    () => (
        <ErrorBoundary
            fallback={(err, reset) => (
                <RootErrorFallback err={err} reset={reset} />
            )}
        >
            <App />
        </ErrorBoundary>
    ),
    document.getElementById("app")!,
);
