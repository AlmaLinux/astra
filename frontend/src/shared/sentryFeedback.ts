export type SentryFeedbackTriggerOptions = {
  allowScreenshot: boolean;
  surface: string;
};

const SUPPORT_FALLBACK_SELECTOR = "[data-astra-support-fallback]";
const SUPPORT_FALLBACK_MAX_ATTEMPTS = 10;

function findFeedbackShadowRoot(): ShadowRoot | null {
  for (const element of document.querySelectorAll<HTMLElement>("body *")) {
    const shadowRoot = element.shadowRoot;

    if (
      shadowRoot !== null
      && (
        shadowRoot.querySelector("form.form") !== null
        || shadowRoot.querySelector('[data-sentry-feedback="true"]') !== null
      )
    ) {
      return shadowRoot;
    }
  }

  return null;
}

function injectSupportFallbackIntoDialog(footerLink: HTMLElement): boolean {
  const mailtoHref = footerLink.getAttribute("href");
  if (mailtoHref === null || !mailtoHref.startsWith("mailto:")) {
    return true;
  }

  const shadowRoot = findFeedbackShadowRoot();
  if (shadowRoot === null) {
    return false;
  }

  const target = shadowRoot.querySelector<HTMLElement>('[data-sentry-feedback="true"]')
    ?? shadowRoot.querySelector<HTMLElement>("form.form")
    ?? shadowRoot.querySelector<HTMLElement>(".dialog__content");
  if (target === null || target.querySelector(SUPPORT_FALLBACK_SELECTOR) !== null) {
    return target !== null;
  }

  // The SDK exposes form lifecycle hooks but no stable footer slot, so Astra injects
  // one minimal fallback mailto note into the rendered dialog when it opens.
  const fallback = document.createElement("p");
  fallback.setAttribute("data-astra-support-fallback", "");
  fallback.style.cssText = "margin: 0.75rem 0 0; font-size: 0.875rem; line-height: 1.4; opacity: 0.72;";
  fallback.append(document.createTextNode("Prefer email? "));

  const fallbackLink = document.createElement("a");
  fallbackLink.setAttribute("data-astra-support-fallback-link", "");
  fallbackLink.href = mailtoHref;
  fallbackLink.textContent = "Email support";
  fallbackLink.style.cssText = "color: inherit; text-decoration: underline;";
  fallback.append(fallbackLink, document.createTextNode("."));

  target.append(fallback);
  return true;
}

function injectSupportFallbackWhenReady(
  footerLink: HTMLElement,
  attemptsRemaining: number = SUPPORT_FALLBACK_MAX_ATTEMPTS,
): void {
  if (injectSupportFallbackIntoDialog(footerLink) || attemptsRemaining <= 1) {
    return;
  }

  window.setTimeout(() => {
    injectSupportFallbackWhenReady(footerLink, attemptsRemaining - 1);
  }, 0);
}

function bindFeedbackLink(
  link: HTMLElement,
  feedback: NonNullable<ReturnType<NonNullable<typeof window.Sentry>["getFeedback"]>>,
  options: SentryFeedbackTriggerOptions,
): void {
  const wrapper = link.closest<HTMLElement>("[data-sentry-feedback-footer]");
  wrapper?.classList.remove("d-none");
  wrapper?.setAttribute("data-sentry-feedback-hidden", "false");

  if (link.getAttribute("data-sentry-feedback-bound") === "true") {
    return;
  }

  link.addEventListener("click", (event: MouseEvent) => {
    event.preventDefault();
  });
  feedback.attachTo(link, {
    autoInject: false,
    enableScreenshot: options.allowScreenshot,
    onFormOpen: () => {
      injectSupportFallbackWhenReady(link);
    },
    showBranding: false,
    showEmail: true,
    showName: true,
    tags: {
      feedback_path: window.location.pathname,
      feedback_screenshot_enabled: options.allowScreenshot ? "true" : "false",
      feedback_surface: options.surface,
    },
  });
  link.setAttribute("data-sentry-feedback-bound", "true");
}

export function attachSentryFeedbackTrigger(
  root: HTMLElement | null,
  options: SentryFeedbackTriggerOptions,
): boolean {
  if (root === null) {
    return false;
  }

  // The footer's "Contact support", and the one on an error page.
  const links = document.querySelectorAll<HTMLElement>("[data-sentry-feedback-link]");
  if (links.length === 0) {
    return false;
  }

  const feedback = window.Sentry?.getFeedback();
  if (feedback === undefined) {
    return false;
  }

  for (const link of links) {
    bindFeedbackLink(link, feedback, options);
  }
  return true;
}
