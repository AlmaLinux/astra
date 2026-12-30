import { afterEach, describe, expect, it, vi } from "vitest";

import { attachSentryFeedbackTrigger } from "../sentryFeedback";

function buildRoot(): HTMLDivElement {
  const root = document.createElement("div");
  document.body.appendChild(root);
  return root;
}

function buildFooterLink(): HTMLElement {
  const footer = document.createElement("footer");
  footer.innerHTML = `
    <a
      class="text-muted"
      href="mailto:support@example.com"
      data-sentry-feedback-link=""
    >Contact Support</a>
    <span class="mx-2">·</span>
  `;
  document.body.appendChild(footer);
  return footer.querySelector("[data-sentry-feedback-link]") as HTMLElement;
}

function buildHiddenAnonymousFooterLink(): HTMLElement {
  const footer = document.createElement("footer");
  footer.innerHTML = `
    <span class="d-none" data-sentry-feedback-footer="" data-sentry-feedback-hidden="true">
      <a
        class="text-muted"
        role="button"
        data-sentry-feedback-link=""
      >Contact Support</a>
    </span>
  `;
  document.body.appendChild(footer);
  return footer.querySelector("[data-sentry-feedback-link]") as HTMLElement;
}

function buildFeedbackShadowForm(): ShadowRoot {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const shadowRoot = host.attachShadow({ mode: "open" });
  shadowRoot.innerHTML = `
    <div class="dialog__content">
      <form class="form">
        <fieldset class="form__right" data-sentry-feedback="true"></fieldset>
      </form>
    </div>
  `;
  return shadowRoot;
}

describe("attachSentryFeedbackTrigger", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("repurposes the shared contact-support link on eligible roots and injects a modal fallback email link", () => {
    const attachTo = vi.fn();
    vi.stubGlobal("window", window);
    vi.stubGlobal("Sentry", {
      getFeedback: () => ({ attachTo }),
    });
    (window as typeof window & { Sentry?: unknown }).Sentry = {
      getFeedback: () => ({ attachTo }),
    } as never;

    const root = buildRoot();
    const footerLink = buildFooterLink();

    const attached = attachSentryFeedbackTrigger(root, {
      allowScreenshot: true,
      surface: "groups-detail",
    });

    expect(attached).toBe(true);
    expect(root.querySelector("[data-sentry-feedback-trigger]" )).toBeNull();
    expect(footerLink.textContent).toBe("Contact Support");
    expect(footerLink.getAttribute("href")).toBe("mailto:support@example.com");

    const clickEvent = new MouseEvent("click", { bubbles: true, cancelable: true });
    footerLink.dispatchEvent(clickEvent);
    expect(clickEvent.defaultPrevented).toBe(true);

    expect(attachTo).toHaveBeenCalledTimes(1);
    expect(attachTo).toHaveBeenCalledWith(
      footerLink,
      expect.objectContaining({
        enableScreenshot: true,
        onFormOpen: expect.any(Function),
        showBranding: false,
        tags: expect.objectContaining({
          feedback_surface: "groups-detail",
        }),
      }),
    );

    const attachOptions = attachTo.mock.calls[0]?.[1];
    expect(attachOptions).toBeDefined();

    const shadowRoot = buildFeedbackShadowForm();
    attachOptions.onFormOpen();

    const fallback = shadowRoot.querySelector("[data-astra-support-fallback]") as HTMLParagraphElement | null;
    expect(fallback).not.toBeNull();
    expect(fallback?.textContent).toContain("Prefer email?");

    const fallbackLink = shadowRoot.querySelector("[data-astra-support-fallback-link]") as HTMLAnchorElement | null;
    expect(fallbackLink?.textContent).toBe("Email support");
    expect(fallbackLink?.getAttribute("href")).toBe("mailto:support@example.com");

    attachOptions.onFormOpen();
    expect(shadowRoot.querySelectorAll("[data-astra-support-fallback]")).toHaveLength(1);
  });

  it("injects the fallback email link even when the feedback dialog renders after onFormOpen", async () => {
    const attachTo = vi.fn();
    (window as typeof window & { Sentry?: unknown }).Sentry = {
      getFeedback: () => ({ attachTo }),
    } as never;

    const root = buildRoot();
    const footerLink = buildFooterLink();

    const attached = attachSentryFeedbackTrigger(root, {
      allowScreenshot: true,
      surface: "groups-detail",
    });

    expect(attached).toBe(true);
    expect(attachTo).toHaveBeenCalledTimes(1);

    const attachOptions = attachTo.mock.calls[0]?.[1];
    expect(attachOptions).toBeDefined();

    attachOptions.onFormOpen();

    const shadowRoot = buildFeedbackShadowForm();
    await new Promise((resolve) => window.setTimeout(resolve, 0));

    const fallbackLink = shadowRoot.querySelector("[data-astra-support-fallback-link]") as HTMLAnchorElement | null;
    expect(fallbackLink?.textContent).toBe("Email support");
    expect(fallbackLink?.getAttribute("href")).toBe("mailto:support@example.com");
    expect(footerLink.getAttribute("href")).toBe("mailto:support@example.com");
  });

  it.each([
    ["the page has no root", false, true, true],
    ["the page has no contact-support link", true, false, true],
    ["Sentry offers no feedback form", true, true, false],
  ])("binds nothing and leaves the link hidden when %s", (_name, hasRoot, hasLink, hasFeedback) => {
    const attachTo = vi.fn();
    vi.stubGlobal("Sentry", { getFeedback: () => (hasFeedback ? { attachTo } : undefined) });
    if (hasLink) {
      buildHiddenAnonymousFooterLink();
    }

    expect(attachSentryFeedbackTrigger(hasRoot ? buildRoot() : null, { allowScreenshot: true, surface: "x" })).toBe(false);

    expect(attachTo).not.toHaveBeenCalled();
    expect(document.querySelector("[data-sentry-feedback-hidden='false']")).toBeNull();
  });

  it("binds a link once however many scripts ask", () => {
    const attachTo = vi.fn();
    vi.stubGlobal("Sentry", { getFeedback: () => ({ attachTo }) });
    buildFooterLink();
    const root = buildRoot();

    expect(attachSentryFeedbackTrigger(root, { allowScreenshot: true, surface: "page" })).toBe(true);
    expect(attachSentryFeedbackTrigger(root, { allowScreenshot: true, surface: "global-footer" })).toBe(true);

    expect(attachTo).toHaveBeenCalledTimes(1);
  });

  it("binds every contact-support link of a page that has one beside the footer's", () => {
    const attachTo = vi.fn();
    vi.stubGlobal("Sentry", { getFeedback: () => ({ attachTo }) });
    const errorCardLink = buildFooterLink();
    const footerLink = buildHiddenAnonymousFooterLink();

    attachSentryFeedbackTrigger(buildRoot(), { allowScreenshot: true, surface: "page" });

    expect(attachTo.mock.calls.map(([link]) => link)).toEqual([errorCardLink, footerLink]);
    expect(document.querySelector("[data-sentry-feedback-hidden='true']")).toBeNull();
  });

  it("adds no email note to the dialog when the link is no mail address", () => {
    const attachTo = vi.fn();
    vi.stubGlobal("Sentry", { getFeedback: () => ({ attachTo }) });
    buildHiddenAnonymousFooterLink();
    attachSentryFeedbackTrigger(buildRoot(), { allowScreenshot: false, surface: "anonymous" });
    const shadowRoot = buildFeedbackShadowForm();

    attachTo.mock.calls[0][1].onFormOpen();

    expect(shadowRoot.querySelector("[data-astra-support-fallback]")).toBeNull();
  });

  it("reveals the hidden anonymous contact-support scaffold only after feedback binds", () => {
    const attachTo = vi.fn();
    (window as typeof window & { Sentry?: unknown }).Sentry = {
      getFeedback: () => ({ attachTo }),
    } as never;

    const root = buildRoot();
    const footerLink = buildHiddenAnonymousFooterLink();
    const footerWrapper = document.querySelector("[data-sentry-feedback-footer]") as HTMLElement;

    expect(footerWrapper.classList.contains("d-none")).toBe(true);
    expect(footerWrapper.getAttribute("data-sentry-feedback-hidden")).toBe("true");

    const attached = attachSentryFeedbackTrigger(root, {
      allowScreenshot: false,
      surface: "anonymous-groups",
    });

    expect(attached).toBe(true);
    expect(footerLink.textContent).toBe("Contact Support");
    expect(footerLink.getAttribute("href")).toBeNull();
    expect(footerWrapper.classList.contains("d-none")).toBe(false);
    expect(footerWrapper.getAttribute("data-sentry-feedback-hidden")).toBe("false");
    expect(attachTo).toHaveBeenCalledWith(
      footerLink,
      expect.objectContaining({
        enableScreenshot: false,
        tags: expect.objectContaining({
          feedback_surface: "anonymous-groups",
        }),
      }),
    );
  });
});