/// <reference types="vite/client" />

declare module "*.vue" {
  import type { DefineComponent } from "vue";

  const component: DefineComponent<Record<string, never>, Record<string, never>, unknown>;
  export default component;
}

declare module "vite/modulepreload-polyfill";

// Chart.js is loaded as a global static asset (not bundled), so we declare
// a minimal interface here instead of importing from the npm package.
interface ChartDataset {
  label?: string;
  data: Array<number | { x: number; y: number }>;
  backgroundColor?: string | string[];
  borderColor?: string | string[];
  borderWidth?: number;
  fill?: boolean;
  tension?: number;
  pointRadius?: number;
}

interface ChartData {
  labels?: string[];
  datasets: ChartDataset[];
}

interface ChartOptions {
  responsive?: boolean;
  maintainAspectRatio?: boolean;
  scales?: Record<string, unknown>;
  plugins?: Record<string, unknown>;
  interaction?: Record<string, unknown>;
  indexAxis?: string;
}

interface ChartConfiguration {
  type: string;
  data: ChartData;
  options?: ChartOptions;
}

interface ChartInstance {
  data: ChartData;
  update(): void;
  destroy(): void;
}

// Pages pass a canvas or its 2D context, and plugin chart types (sankey) bring their own configs.
interface ChartConstructor {
  register?: (plugin: unknown) => void;
  defaults?: { color?: string; borderColor?: string; elements?: { arc?: { borderColor?: string } } };
  instances?: Record<string, { update(): void }>;
  new (...args: unknown[]): ChartInstance;
}

interface Window {
  Chart?: ChartConstructor | { Chart: ChartConstructor };
  luxon?: {
    DateTime: {
      fromMillis: (value: number) => {
        toFormat: (format: string) => string;
      };
    };
  };
  // core/js/templated_email.js, a static script, drives the ComposeCard editors and previews.
  TemplatedEmailComposeRegistry?: {
    initAll: (root?: ParentNode) => void;
    getAll: () => import("./email-tools/compose-actions").ComposeInstance[];
  };
  TemplatedEmailComposePreview?: {
    schedulePreviewRefresh: (compose: import("./email-tools/compose-actions").ComposeInstance, delayMs: number) => void;
  };
  // Set by entrypoints/sentryBrowser.ts for base.html's inline Sentry.init script.
  Sentry?: typeof import("@sentry/browser");
  astraScrubSentryEvent?: <T>(event: T) => T;
  __astraSentryBrowserState?: {
    footerFeedbackBound: boolean;
    readyListenerInstalled: boolean;
  };
}
