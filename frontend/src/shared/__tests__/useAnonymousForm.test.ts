import { afterEach, describe, expect, it, vi } from "vitest";

import { useAnonymousForm } from "../composables/useAnonymousForm";

const apiForm = {
  is_bound: false,
  non_field_errors: [],
  fields: [
    { name: "username", id: "id_username", widget: "text", value: "", required: true, disabled: false, errors: [], attrs: {} },
    { name: "over_16", id: "id_over_16", widget: "checkbox", value: "on", checked: false, required: true, disabled: false, errors: [], attrs: {} },
  ],
};

function stubFetch(responses: Array<{ body: object; status?: number }>): ReturnType<typeof vi.fn> {
  const queue = [...responses];
  const fetchMock = vi.fn(async () => {
    const next = queue.shift()!;
    return new Response(JSON.stringify(next.body), { status: next.status ?? 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("useAnonymousForm", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("loads the form and extra data from the API with the query", async () => {
    const fetchMock = stubFetch([{ body: { username: "alice", form: apiForm } }]);
    const { page, load } = useAnonymousForm<{ username: string }>("/api/v1/auth/x", "csrf");

    expect(await load("?token=abc")).toBe(true);

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/auth/x?token=abc");
    expect(page.value?.username).toBe("alice");
    expect(page.value?.form.fields).toHaveLength(2);
  });

  it("reports why the page could not load", async () => {
    stubFetch([{ body: { ok: false, error: "This link has expired." }, status: 400 }]);
    const { page, loadError, load } = useAnonymousForm("/api/v1/auth/x", "csrf");

    expect(await load()).toBe(false);

    expect(loadError.value).toBe("This link has expired.");
    expect(page.value).toBeNull();
  });

  it("posts the field values with the page's CSRF token, checkboxes as booleans", async () => {
    stubFetch([{ body: { form: apiForm } }, { body: { ok: true, username: "alice" } }]);
    const { page, load, submit } = useAnonymousForm("/api/v1/auth/x", "page-csrf");
    await load();
    page.value!.form.fields[0].value = "alice";
    page.value!.form.fields[1].checked = true;

    const result = await submit("?invite=i");

    const [url, init] = (fetch as ReturnType<typeof vi.fn>).mock.calls[1] as [string, RequestInit];
    expect(url).toBe("/api/v1/auth/x?invite=i");
    expect(init.method).toBe("POST");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("page-csrf");
    expect(JSON.parse(init.body as string)).toEqual({ username: "alice", over_16: true });
    expect(result.ok).toBe(true);
  });

  it("puts field errors on the fields and form-wide errors on the form", async () => {
    stubFetch([
      { body: { form: apiForm } },
      { body: { ok: false, errors: { username: ["Taken."], __all__: ["Try later."] } }, status: 429 },
    ]);
    const { page, load, submit } = useAnonymousForm("/api/v1/auth/x", "csrf");
    await load();

    const result = await submit();

    expect(result.ok).toBe(false);
    expect(page.value!.form.fields[0].errors).toEqual(["Taken."]);
    expect(page.value!.form.nonFieldErrors).toEqual(["Try later."]);
  });

  it("shows a rejection without field errors as a form-wide error", async () => {
    stubFetch([{ body: { form: apiForm } }, { body: { ok: false, error: "Registration is closed." }, status: 403 }]);
    const { page, load, submit } = useAnonymousForm("/api/v1/auth/x", "csrf");
    await load();

    await submit();

    expect(page.value!.form.nonFieldErrors).toEqual(["Registration is closed."]);
  });
});
