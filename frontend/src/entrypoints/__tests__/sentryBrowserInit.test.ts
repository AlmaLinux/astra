import { afterEach, describe, expect, it, vi } from "vitest";

type InitOptions = {
  beforeSend: (event: unknown) => unknown;
  beforeSendSpan: (span: unknown) => unknown;
  beforeBreadcrumb: (breadcrumb: unknown) => unknown;
  initialScope: { tags: Record<string, string> };
  tracesSampleRate: number;
};

const sentry = {
  init: vi.fn(),
  addEventProcessor: vi.fn(),
  browserTracingIntegration: vi.fn(() => ({ name: "tracing" })),
  browserSessionIntegration: vi.fn(() => ({ name: "session" })),
  feedbackIntegration: vi.fn(() => ({ name: "feedback" })),
  replayIntegration: vi.fn((options: unknown) => ({ name: "replay", options })),
};

vi.mock("@sentry/browser", () => sentry);
vi.mock("../../shared/sentryFeedback", () => ({ attachSentryFeedbackTrigger: vi.fn() }));

const CONFIG = {
  dsn: "https://public@example.ingest.sentry.io/1",
  environment: "test",
  release: "r1",
  tunnel: "/_ci/envelope/",
  tracesSampleRate: 1,
  replaysSessionSampleRate: 0.1,
  replaysOnErrorSampleRate: 1,
};

// Mirrors base.html: the JSON config plus the replay marker its `sentry_replay_integration` block fills.
function renderPage(url: string, replay: "on" | ""): void {
  window.history.replaceState({}, "", url);
  document.head.insertAdjacentHTML(
    "beforeend",
    `<meta name="sentry-replay" content="${replay}">`
      + `<script id="sentry-browser-config" type="application/json">${JSON.stringify(CONFIG)}</script>`,
  );
}

async function initialisedOptions(): Promise<InitOptions> {
  await import("../sentryBrowser");
  expect(sentry.init).toHaveBeenCalledTimes(1);
  return sentry.init.mock.calls[0][0] as InitOptions;
}

describe("sentryBrowser Sentry.init", () => {
  afterEach(() => {
    document.head.innerHTML = "";
    window.history.replaceState({}, "", "/");
    for (const fn of Object.values(sentry)) {
      fn.mockClear();
    }
    vi.resetModules();
  });

  it("keeps link secrets out of events, spans, breadcrumbs, tags and replay events", async () => {
    renderPage("/organizations/claim/CLAIM-SECRET/?token=TOKEN-SECRET#credential=CRED-SECRET", "on");

    const options = await initialisedOptions();

    const event = {
      transaction: "/organizations/claim/CLAIM-SECRET/",
      request: {
        url: "http://localhost/elections/1/vote/#credential=CRED-SECRET",
        headers: { Referer: "http://localhost/login/?next=/organizations/claim/CLAIM-SECRET/" },
      },
    };
    expect(JSON.stringify(options.beforeSend(event))).not.toMatch(/SECRET/);
    const span = {
      name: "GET http://localhost/x/?token=TOKEN-SECRET",
      attributes: { "url.full": "http://localhost/x/?token=TOKEN-SECRET", "url.fragment": "#credential=CRED-SECRET" },
    };
    expect(JSON.stringify(options.beforeSendSpan(span))).not.toMatch(/SECRET/);
    expect(JSON.stringify(options.beforeBreadcrumb({ data: { from: "/a/?invite=INVITE-SECRET", to: "/b/#receipt=R-SECRET" } }))).not.toMatch(
      /SECRET/,
    );
    expect(options.initialScope.tags.thin_shell_path).toBe("/organizations/claim/[redacted]/");

    // Replay events skip beforeSend, so they are scrubbed by a global event processor.
    expect(sentry.addEventProcessor).toHaveBeenCalledTimes(1);
    const processor = sentry.addEventProcessor.mock.calls[0][0] as (event: unknown) => unknown;
    expect(JSON.stringify(processor({ type: "replay_event", urls: ["http://localhost/a/?token=TOKEN-SECRET"] }))).not.toMatch(/SECRET/);
  });

  it("drops events from browser extensions", async () => {
    renderPage("/groups/", "on");

    const options = (await initialisedOptions()) as unknown as { denyUrls: RegExp[] };

    expect(options.denyUrls.some((pattern) => pattern.test("chrome-extension://abc/content.js"))).toBe(true);
    expect(options.denyUrls.some((pattern) => pattern.test("https://example.com/app.js"))).toBe(false);
  });

  it("scrubs replay recording events when replay is on", async () => {
    renderPage("/groups/", "on");

    await initialisedOptions();

    const { beforeAddRecordingEvent } = sentry.replayIntegration.mock.calls[0][0] as {
      beforeAddRecordingEvent: (event: unknown) => unknown;
    };
    expect(JSON.stringify(beforeAddRecordingEvent({ data: { payload: { href: "/a/?token=TOKEN-SECRET" } } }))).not.toMatch(/SECRET/);
  });

  it("leaves replay out on pages whose template empties the replay block", async () => {
    renderPage("/login/", "");

    await initialisedOptions();

    expect(sentry.replayIntegration).not.toHaveBeenCalled();
  });
});
