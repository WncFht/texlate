import { ErrorBoundary } from "solid-js";
import { render } from "solid-js/web";
import App from "./App";
import ErrorFallback from "./components/ErrorFallback";
import { t } from "./i18n";
import "./styles/app.css";

document.title = `${t.appName} — ${t.tagline}`;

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
