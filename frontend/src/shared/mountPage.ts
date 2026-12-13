import { createApp, type App, type Component } from "vue";

import { attachSentryFeedbackTrigger } from "./sentryFeedback";

export interface MountPageOptions {
  /** Attaches the Sentry feedback trigger to the root, tagged with this surface name. */
  sentrySurface?: string;
  /**
   * Mounts into a fresh child element carrying this attribute instead of the root itself, so tests
   * and e2e specs can tell the server-rendered fallback apart from the mounted Vue app.
   */
  childRootAttribute?: string;
}

/**
 * Mounts a page component with the bootstrap read from its root element.
 * Returns null when the root is missing or its bootstrap is incomplete.
 */
export function mountPage<Bootstrap>(
  root: HTMLElement | null,
  component: Component<{ bootstrap: Bootstrap }>,
  readBootstrap: (root: HTMLElement) => Bootstrap | null,
  options: MountPageOptions = {},
): App<Element> | null {
  if (root === null) {
    return null;
  }
  // Read before mounting: some bootstraps come from <script> payloads that Vue's mount clears.
  const bootstrap = readBootstrap(root);
  if (bootstrap === null) {
    return null;
  }

  let mountPoint = root;
  if (options.childRootAttribute !== undefined) {
    mountPoint = document.createElement("div");
    mountPoint.setAttribute(options.childRootAttribute, "");
    root.replaceChildren(mountPoint);
  }

  const app = createApp(component, { bootstrap });
  app.mount(mountPoint);
  if (options.sentrySurface !== undefined) {
    attachSentryFeedbackTrigger(root, { allowScreenshot: true, surface: options.sentrySurface });
  }
  return app;
}

export function onDomReady(callback: () => void): void {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", callback, { once: true });
  } else {
    callback();
  }
}
