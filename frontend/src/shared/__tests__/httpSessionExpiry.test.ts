import { afterEach, describe, expect, it, vi } from "vitest";

import { getJson, HttpError, postForm, postJson } from "../http";

const expired = () => new Response(JSON.stringify({ ok: false, error: "Authentication required." }), { status: 403 });

function stubLocation(pathname: string, search = ""): ReturnType<typeof vi.fn> {
  const assign = vi.fn();
  vi.stubGlobal("location", { pathname, search, assign, href: `http://localhost${pathname}${search}` });
  return assign;
}

describe("expired session", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends a GET that is answered 'Authentication required.' to the login page, then back here", async () => {
    const assign = stubLocation("/elections/7/", "?tab=votes");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(expired()));

    await expect(getJson("/api/v1/thing")).rejects.toBeInstanceOf(HttpError);

    expect(assign).toHaveBeenCalledTimes(1);
    const target = new URL(assign.mock.calls[0][0] as string, "http://x.example");
    expect(target.pathname).toBe("/login/");
    expect(target.searchParams.get("next")).toBe("/elections/7/?tab=votes");
  });

  it("goes to the login URL the page publishes, and does not redirect from it", async () => {
    const templates = JSON.parse(document.getElementById("site-url-templates")!.textContent!);
    document.getElementById("site-url-templates")!.textContent = JSON.stringify({ ...templates, login: "/sign-in/" });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(expired()));

    const assign = stubLocation("/elections/7/");
    await expect(getJson("/api/v1/thing")).rejects.toBeInstanceOf(HttpError);
    expect(new URL(assign.mock.calls[0][0] as string, "http://x.example").pathname).toBe("/sign-in/");

    const signInAssign = stubLocation("/sign-in/");
    await expect(getJson("/api/v1/thing")).rejects.toBeInstanceOf(HttpError);
    expect(signInAssign).not.toHaveBeenCalled();
  });

  it("does the same for POSTs", async () => {
    const assign = stubLocation("/send-mail/");
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => expired()));

    const form = await postForm("/api/v1/thing", new URLSearchParams());
    const json = await postJson("/api/v1/thing", {});

    expect(form.ok).toBe(false);
    expect(json.ok).toBe(false);
    expect(assign).toHaveBeenCalledTimes(2);
  });

  it("leaves other 403 answers to the page", async () => {
    const assign = stubLocation("/groups/");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: "You may not do that." }), { status: 403 })));

    await expect(getJson("/api/v1/thing")).rejects.toBeInstanceOf(HttpError);

    expect(assign).not.toHaveBeenCalled();
  });

  it("does not redirect from the login pages themselves", async () => {
    const assign = stubLocation("/login/");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(expired()));

    await expect(getJson("/api/v1/thing")).rejects.toBeInstanceOf(HttpError);

    expect(assign).not.toHaveBeenCalled();
  });
});
