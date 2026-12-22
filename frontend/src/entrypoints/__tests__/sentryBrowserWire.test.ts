import { afterEach, expect, it, vi } from "vitest";

vi.mock("../../shared/sentryFeedback", () => ({ attachSentryFeedbackTrigger: vi.fn() }));

// The real SDK, unlike sentryBrowserInit.test.ts: an SDK upgrade can stop calling one of our scrubbing
// hooks or start collecting more, which only shows in what it sends.
const CONFIG = {
  dsn: "https://public@example.ingest.sentry.io/1",
  environment: "test",
  release: "r1",
  tunnel: "/_ci/envelope/",
  tracesSampleRate: 1,
  replaysSessionSampleRate: 0,
  replaysOnErrorSampleRate: 0,
};

afterEach(async () => {
  await window.Sentry?.close();
  vi.unstubAllGlobals();
  document.head.innerHTML = "";
  window.history.replaceState({}, "", "/");
});

it("sends errors and traces of a page with secrets in its URL without the secrets", async () => {
  const sent: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (_url: string, init: RequestInit) => {
    sent.push(typeof init.body === "string" ? init.body : new TextDecoder().decode(init.body as Uint8Array<ArrayBuffer>));
    return new Response("{}");
  }));
  document.cookie = "theme=COOKIE-SECRET; path=/";
  window.history.replaceState({}, "", "/organizations/claim/CLAIM-SECRET/?token=TOKEN-SECRET&page=2#credential=CRED-SECRET");
  document.head.insertAdjacentHTML(
    "beforeend",
    `<meta name="sentry-replay" content="">`
      + `<script id="sentry-browser-config" type="application/json">${JSON.stringify(CONFIG)}</script>`,
  );

  await import("../sentryBrowser");
  const Sentry = window.Sentry!;
  await Sentry.startSpan({ name: `GET ${window.location.href}`, op: "http.client" }, async () => {
    Sentry.captureException(new Error(`failed to load ${window.location.href}`));
  });
  Sentry.getActiveSpan()?.end();
  await Sentry.flush(2000);

  const wire = sent.join("\n");
  expect(wire).toMatch(/"type":"event"/);
  expect(wire).toMatch(/"type":"(span|transaction)"/);
  expect(wire).toContain("page=2");
  expect(wire).not.toMatch(/.{0,120}[A-Z]+-SECRET/);
  // Sentry must not store the address the envelope came from either.
  expect(wire).toContain('"infer_ip":"never"');
});
