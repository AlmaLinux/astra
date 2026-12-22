/// <reference types="vite/client" />

declare module "*.vue" {
  import type { DefineComponent } from "vue";

  const component: DefineComponent<Record<string, never>, Record<string, never>, unknown>;
  export default component;
}

declare module "vite/modulepreload-polyfill";

interface Window {
  // Set by entrypoints/sentryBrowser.ts, which also runs Sentry.init.
  Sentry?: typeof import("@sentry/browser");
  __astraSentryBrowserState?: {
    footerFeedbackBound: boolean;
    readyListenerInstalled: boolean;
  };
}
