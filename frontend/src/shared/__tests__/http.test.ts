import { afterEach, describe, expect, it, vi } from "vitest";

import { applyFieldErrors, errorMessage, getJson, HttpError, postForm, postJson } from "../http";

describe("postForm", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("posts the body with the cookie's CSRF token and returns the JSON payload on success", async () => {
    document.cookie = "csrftoken=cookie-token";
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true, id: 7 })));
    vi.stubGlobal("fetch", fetchMock);
    const body = new FormData();
    body.set("name", "x");

    const result = await postForm<{ id: number }>("/api/v1/thing", body);

    expect(fetchMock).toHaveBeenCalledWith("/api/v1/thing", {
      method: "POST",
      body,
      headers: { Accept: "application/json", "X-CSRFToken": "cookie-token" },
      credentials: "same-origin",
    });
    expect(result).toEqual({ ok: true, data: { ok: true, id: 7 }, error: "", errors: {} });
  });

  it("never sends the CSRF token to another origin", async () => {
    document.cookie = "csrftoken=cookie-token";
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true })));
    vi.stubGlobal("fetch", fetchMock);

    for (const url of ["https://evil.example/x", "//evil.example/x"]) {
      expect(await postForm(url, new FormData(), "Refused.")).toEqual({ ok: false, data: null, error: "Refused.", errors: {} });
    }
    expect(fetchMock).not.toHaveBeenCalled();

    expect((await postForm(`${window.location.origin}/api/v1/thing`, new FormData())).ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("returns field errors and the error message from a rejected submission", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ ok: false, error: "Nope.", errors: { name: ["Required."], __all__: ["Bad."] } }), { status: 400 }),
      ),
    );

    const result = await postForm("/api/v1/thing", new FormData());

    expect(result.ok).toBe(false);
    expect(result.error).toBe("Nope.");
    expect(result.errors).toEqual({ name: ["Required."], __all__: ["Bad."] });
  });

  it("asks to wait when a proxy or an overloaded app refuses without JSON, and keeps a JSON error", async () => {
    const busy = "The site is busy or you've made too many requests. Please wait a minute and try again.";
    for (const status of [429, 503]) {
      vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => new Response("<html>Blocked</html>", { status })));
      expect((await postForm("/api/v1/thing", new FormData(), "Could not save.")).error).toBe(busy);
      const failure = await getJson("/api/v1/thing").catch((caught: unknown) => caught);
      expect(errorMessage(failure, "Unable to load.")).toBe(busy);

      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(async () => new Response(JSON.stringify({ ok: false, error: "Try in an hour." }), { status })),
      );
      expect((await postJson("/api/v1/thing", {})).error).toBe("Try in an hour.");
    }
  });

  it("treats non-JSON error responses and network failures as failures with a generic message", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<html>500</html>", { status: 500 })));
    expect(await postForm("/api/v1/thing", new FormData(), "Could not save.")).toEqual({
      ok: false,
      data: null,
      error: "Could not save.",
      errors: {},
    });

    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    expect((await postForm("/api/v1/thing", new FormData(), "Could not save.")).error).toBe("Could not save.");
  });

  it("fails a 2xx response whose payload says ok: false", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: false, error: "Refused." }))));

    const result = await postForm("/api/v1/thing", new FormData());

    expect(result.ok).toBe(false);
    expect(result.error).toBe("Refused.");
  });
});

describe("postJson", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends a JSON body and reports the server's error message", async () => {
    document.cookie = "csrftoken=cookie-token";
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: false, error: "Too late." }), { status: 400 }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await postJson("/api/v1/thing", { action: "x" }, "Could not save.");

    expect(fetchMock).toHaveBeenCalledWith("/api/v1/thing", {
      method: "POST",
      body: JSON.stringify({ action: "x" }),
      headers: { Accept: "application/json", "X-CSRFToken": "cookie-token", "Content-Type": "application/json" },
      credentials: "same-origin",
    });
    expect(result).toEqual({ ok: false, data: { ok: false, error: "Too late." }, error: "Too late.", errors: {} });
  });
});

describe("getJson", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("throws an HttpError carrying the status and the JSON error payload", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: "Nope." }), { status: 403 })));

    const failure = await getJson("/api/v1/thing").catch((caught: unknown) => caught);

    expect(failure).toBeInstanceOf(HttpError);
    expect((failure as HttpError).status).toBe(403);
    expect(errorMessage((failure as HttpError).payload, "Fallback.")).toBe("Nope.");
  });
});

describe("applyFieldErrors", () => {
  it("sets each field's errors, clears stale ones, and returns the form-wide errors", () => {
    const fields = [
      { name: "a", errors: ["old"] },
      { name: "b", errors: [] as string[] },
    ];

    const nonFieldErrors = applyFieldErrors(fields, { b: ["Required."], __all__: ["Bad."] });

    expect(fields).toEqual([
      { name: "a", errors: [] },
      { name: "b", errors: ["Required."] },
    ]);
    expect(nonFieldErrors).toEqual(["Bad."]);
  });

  it("returns the errors of a hidden input with the form-wide ones", () => {
    const fields = [{ name: "username", widget: "hidden", errors: [] as string[] }];

    expect(applyFieldErrors(fields, { username: ["Already taken."] })).toEqual(["Already taken."]);
  });
});
