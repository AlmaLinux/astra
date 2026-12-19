import "vite/modulepreload-polyfill";

import * as SentryBrowser from "@sentry/browser";

import { onDomReady } from "../shared/mountPage";
import { attachSentryFeedbackTrigger } from "../shared/sentryFeedback";
import { scrubSentryEvent } from "../shared/sentryScrub";

window.Sentry = SentryBrowser;
window.astraScrubSentryEvent = scrubSentryEvent;

const browserState = window.__astraSentryBrowserState ?? {
  footerFeedbackBound: false,
  readyListenerInstalled: false,
};
window.__astraSentryBrowserState = browserState;

function bindGlobalFooterFeedback(): void {
  if (browserState.footerFeedbackBound) {
    return;
  }

  browserState.footerFeedbackBound = attachSentryFeedbackTrigger(document.body, {
    allowScreenshot: true,
    surface: "global-footer",
  });
}

if (!browserState.readyListenerInstalled) {
  document.addEventListener("astra:sentry-ready", () => {
    bindGlobalFooterFeedback();
  });
  browserState.readyListenerInstalled = true;
}

onDomReady(bindGlobalFooterFeedback);

export {};