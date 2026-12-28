import { afterEach, describe, expect, it, vi } from "vitest";

import { readCsrfToken } from "../csrf";

// jsdom serves over http and drops a `__Host-` cookie set without TLS, so the cookie string is stubbed.
function stubCookies(cookies: string): void {
  vi.spyOn(document, "cookie", "get").mockReturnValue(cookies);
}

describe("readCsrfToken", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("reads the plain cookie the dev stack uses", () => {
    stubCookies("sessionid=abc; csrftoken=plain-token");

    expect(readCsrfToken()).toBe("plain-token");
  });

  it("gives an empty token when the visitor has none yet", () => {
    stubCookies("sessionid=abc");

    expect(readCsrfToken()).toBe("");
  });

  it("reads the __Host- cookie production uses, ignoring a plain one a sibling host could have set", () => {
    stubCookies("csrftoken=planted; __Host-csrftoken=real%20token");

    expect(readCsrfToken()).toBe("real token");
  });
});
