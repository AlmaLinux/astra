import { test as base, expect, type Page } from "@playwright/test";

// Every spec imports `test`/`expect` from here, so every test checks the links it gets to see.
// Before each page.goto() and at the end of the test, all same-origin links rendered on the current page
// are fetched (as the same user, following redirects); any 4xx/5xx fails the test. This catches links
// that the UI renders in a state where their target does not exist (e.g. an audit log for an open election).

// GET on a logout URL would end the session (and admin's is POST-only), so it is never followed.
const UNFOLLOWED_PATH = /\/logout\/?$/;
// Logs name the administrator, whose profile is the 404 page for everyone else.
const HIDDEN_PROFILES = /^\/user\/admin\/$/;

async function renderedSameOriginLinks(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const urls = new Set<string>();
    for (const anchor of Array.from(document.querySelectorAll<HTMLAnchorElement>("a[href]"))) {
      const raw = anchor.getAttribute("href") ?? "";
      if (raw === "" || raw.startsWith("#") || /^(mailto|tel|javascript):/i.test(raw)) {
        continue;
      }
      const url = new URL(anchor.href);
      if (url.origin !== window.location.origin) {
        continue;
      }
      url.hash = "";
      urls.add(url.toString());
    }
    return [...urls];
  });
}

export const test = base.extend({
  page: async ({ page }, use, testInfo) => {
    const statusByUrl = new Map<string, number>();
    const broken = new Set<string>();

    const checkRenderedLinks = async (): Promise<void> => {
      if (page.isClosed()) {
        return;
      }
      const current = new URL(page.url());
      // Skip blank/download pages, and Django admin, whose links Django itself owns.
      if (!current.protocol.startsWith("http") || current.pathname.startsWith("/admin/")) {
        return;
      }
      for (const url of await renderedSameOriginLinks(page)) {
        const { pathname } = new URL(url);
        if (UNFOLLOWED_PATH.test(pathname) || HIDDEN_PROFILES.test(pathname)) {
          continue;
        }
        let status = statusByUrl.get(url);
        if (status === undefined) {
          status = (await page.request.get(url, { maxRedirects: 5, failOnStatusCode: false })).status();
          statusByUrl.set(url, status);
        }
        if (status >= 400) {
          broken.add(`${current.pathname}${current.search} links to ${url} (HTTP ${status})`);
        }
      }
    };

    // The policy is report-only (or enforced); either way the browser fires this event for each violation.
    const violations = new Set<string>();
    await page.exposeFunction("__reportCspViolation", (description: string) => violations.add(description));
    await page.addInitScript(() => {
      document.addEventListener("securitypolicyviolation", (event) => {
        const report = window as unknown as { __reportCspViolation: (description: string) => void };
        report.__reportCspViolation(
          `${event.violatedDirective} blocked ${event.blockedURI || "inline"} on ${window.location.pathname}`,
        );
      });
    });

    const goto = page.goto.bind(page);
    page.goto = async (url, options) => {
      await checkRenderedLinks();
      return goto(url, options);
    };

    await use(page);

    // A failed test already reports its own error; its page may be mid-state.
    if (testInfo.status === testInfo.expectedStatus) {
      await checkRenderedLinks();
      expect([...broken], "pages rendered links that do not resolve").toEqual([]);
      expect([...violations], "pages violated the Content-Security-Policy").toEqual([]);
    }
  },
});

export { expect };
