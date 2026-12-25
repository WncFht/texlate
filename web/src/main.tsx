import { ErrorBoundary } from "solid-js";
import { render } from "solid-js/web";
import App from "./App";
import { t } from "./i18n";
import "./styles/app.css";

document.title = `${t.appName} — ${t.tagline}`;

render(
    () => (
        <ErrorBoundary
            fallback={(err, reset) => (
                <main class="reader-fatal">
                    <p>{err instanceof Error ? err.message : String(err)}</p>
                    <a
                        class="btn-ghost"
                        href="#/"
                        onClick={() => {
                            window.location.hash = "#/";
                            reset();
                        }}
                    >
                        ← {t.reader.back}
                    </a>
                </main>
            )}
        >
            <App />
        </ErrorBoundary>
    ),
    document.getElementById("app")!,
);
