import "vite/modulepreload-polyfill";

import * as Sentry from "@sentry/browser";

import { onDomReady } from "../shared/mountPage";
import { attachSentryFeedbackTrigger } from "../shared/sentryFeedback";
import { scrubSentryEvent } from "../shared/sentryScrub";

window.Sentry = Sentry;

const browserState = window.__astraSentryBrowserState ?? {
  footerFeedbackBound: false,
  readyListenerInstalled: false,
};
window.__astraSentryBrowserState = browserState;

interface SentryBrowserConfig {
  dsn: string;
  environment: string;
  release: string | null;
  tunnel: string;
  tracesSampleRate: number;
  replaysSessionSampleRate: number;
  replaysOnErrorSampleRate: number;
}

// The SDK collects every category that isn't listed. The type makes the build fail when an update
// adds one, so each is a decision.
const DATA_COLLECTION = {
  // Off also tells Sentry not to store the visitor's IP address.
  userInfo: false,
  cookies: false,
  // The browser's name and the referring page (scrubbed), never the responses'.
  httpHeaders: { request: true, response: false },
  httpBodies: [],
  // Kept to tell pages apart; `scrubSentryEvent` redacts the secret ones.
  urlQueryParams: true,
  graphQL: { document: false, variables: false },
  genAI: { inputs: false, outputs: false },
  mcp: { inputs: false, outputs: false },
  databaseQueryData: false,
  queues: false,
  stackFrameVariables: false,
  frameContextLines: 5,
} satisfies Sentry.ExhaustiveDataCollection;

function initSentry(): void {
  const configElement = document.getElementById("sentry-browser-config");
  if (configElement === null) {
    return;
  }
  const config = JSON.parse(configElement.textContent ?? "") as SentryBrowserConfig;

  const pageLabels = { thin_shell_path: scrubSentryEvent(window.location.pathname) };
  const integrations: Parameters<typeof Sentry.addIntegration>[0][] = [
    Sentry.browserTracingIntegration(),
    Sentry.browserSessionIntegration(),
    Sentry.feedbackIntegration({
      autoInject: false,
      enableScreenshot: false,
      showBranding: false,
      useSentryUser: false,
      showEmail: true,
      showName: true,
    }),
  ];
  // base.html's `sentry_replay_integration` block renders "on"; pages where people type secrets
  // empty it to drop replay.
  if (document.querySelector('meta[name="sentry-replay"]')?.getAttribute("content") === "on") {
    integrations.push(
      Sentry.replayIntegration({
        maskAllText: false,
        maskAllInputs: true,
        blockAllMedia: false,
        // The recording carries navigation URLs and DOM attributes of its own.
        beforeAddRecordingEvent: scrubSentryEvent,
      }),
    );
  }

  Sentry.init({
    dsn: config.dsn,
    environment: config.environment,
    release: config.release || undefined,
    tunnel: config.tunnel,
    integrations,
    // The global onerror handler captures every uncaught error on the page, including
    // ones thrown by user-installed browser extensions injected into our markup. Those
    // are not our bugs and they get tagged with whatever release is deployed, so drop
    // any event whose stack frames come from an extension or browser-internal script.
    denyUrls: [
      /^chrome-extension:\/\//i,
      /^moz-extension:\/\//i,
      /^safari-(web-)?extension:\/\//i,
      /^chrome:\/\//i,
      /^resource:\/\//i,
    ],
    // Reset, activation, claim and invitation links and the voting credential are bearer
    // secrets that sit in the page URL, which the SDK attaches to events, spans and breadcrumbs.
    beforeSend: scrubSentryEvent,
    beforeSendSpan: scrubSentryEvent,
    beforeBreadcrumb: scrubSentryEvent,
    dataCollection: DATA_COLLECTION,
    // Errors carry tags; spans carry attributes.
    initialScope: { tags: pageLabels, attributes: pageLabels },
    tracesSampleRate: config.tracesSampleRate,
    replaysSessionSampleRate: config.replaysSessionSampleRate,
    replaysOnErrorSampleRate: config.replaysOnErrorSampleRate,
  });
  // Replay events carry their own URL list and skip `beforeSend`, but they do run event processors.
  Sentry.addEventProcessor(scrubSentryEvent);
  document.dispatchEvent(new CustomEvent("astra:sentry-ready"));
}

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

initSentry();
onDomReady(bindGlobalFooterFeedback);
