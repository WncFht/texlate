import { ErrorBoundary } from "solid-js";
import { render } from "solid-js/web";
import App from "./App";
import ErrorFallback from "./components/ErrorFallback";
import { t } from "./i18n";
import { prefetchReader, preloadReaderData } from "./prefetch";
import { readerTaskIdOfHash } from "./router";
import "./styles/app.css";

document.title = `${t.appName} — ${t.tagline}`;

const bootReaderId = readerTaskIdOfHash(window.location.hash);
if (bootReaderId) {
    prefetchReader();
    preloadReaderData(bootReaderId);
}

render(
    () => (
        <ErrorBoundary
            fallback={(err, reset) => <ErrorFallback err={err} reset={reset} />}
        >
            <App />
        </ErrorBoundary>
    ),
    document.getElementById("app")!,
);
