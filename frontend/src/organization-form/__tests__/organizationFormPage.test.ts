import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import OrganizationFormPage from "../OrganizationFormPage.vue";
import type { OrganizationFormBootstrap } from "../types";

const createBootstrap: OrganizationFormBootstrap = {
  mode: "create",
  apiUrl: "/api/v1/organizations/create/detail",
  submitUrl: "/api/v1/organizations/create",
  cancelUrl: "/organizations/",
  membershipRequestUrlTemplate: "/organization/__organization_id__/membership/request/",
  representativeSearchUrl: "",
  privacyPolicyUrl: "/privacy-policy/",
};

const editBootstrap: OrganizationFormBootstrap = {
  ...createBootstrap,
  mode: "edit",
  apiUrl: "/api/v1/organizations/7/edit/detail",
  submitUrl: "/api/v1/organizations/7/edit",
  cancelUrl: "/organization/7/",
  membershipRequestUrlTemplate: "",
  representativeSearchUrl: "/api/v1/organizations/representatives/search?organization_id=7",
};

const requiredFields = new Set(["name", "website", "country_code", "business_contact_name", "business_contact_email"]);

function formField(name: string, value = "") {
  return {
    name,
    id: `id_${name}`,
    widget: "text",
    value,
    required: requiredFields.has(name),
    disabled: false,
    errors: [] as string[],
    attrs: {} as Record<string, string>,
  };
}

function detailPayload({ representative, logoUrl = "" }: { representative?: string; logoUrl?: string } = {}) {
  const values: Record<string, string> = {
    name: "Acme",
    website_logo: "",
    website: "https://acme.example/",
    logo: "",
    street: "",
    city: "",
    state: "",
    postal_code: "",
    country_code: "US",
    billing_notes: "",
    business_contact_name: "Biz",
    business_contact_email: "biz@acme.example",
    business_contact_phone: "",
    pr_marketing_contact_name: "",
    pr_marketing_contact_email: "",
    pr_marketing_contact_phone: "",
    technical_contact_name: "",
    technical_contact_email: "",
    technical_contact_phone: "",
  };
  if (representative !== undefined) {
    values.representative = representative;
  }
  return {
    logo_url: logoUrl,
    logo_formats: ["PNG", "JPEG", "GIF", "WEBP"],
    logo_max_bytes: 5 * 1024 * 1024,
    logo_max_pixels: 1024 * 1024,
    representative_full_name: representative ? "Bob Example" : "",
    form: {
      is_bound: false,
      non_field_errors: [],
      fields: Object.entries(values).map(([name, value]) =>
        name === "country_code"
          ? { ...formField(name, value), widget: "select", options: COUNTRY_OPTIONS }
          : formField(name, value),
      ),
    },
  };
}

const COUNTRY_OPTIONS = [
  { value: "", label: "Select a country..." },
  { value: "CA", label: "Canada - CA" },
  { value: "US", label: "United States - US" },
];

function stubApi(detail: object, submit?: { status: number; body: object }, detailStatus = 200) {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === "POST" && submit) {
      return new Response(JSON.stringify(submit.body), { status: submit.status });
    }
    return new Response(JSON.stringify(detail), { status: detailStatus });
  });
  vi.stubGlobal("fetch", fetchMock);
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  return { fetchMock, assign };
}

async function mountPage(bootstrap: OrganizationFormBootstrap) {
  const wrapper = mount(OrganizationFormPage, { props: { bootstrap }, attachTo: document.body });
  await flushPromises();
  return wrapper;
}

function postedForm(fetchMock: ReturnType<typeof vi.fn>): [string, FormData, Record<string, string>] {
  const [url, init] = fetchMock.mock.calls.find(([, init]) => (init as RequestInit | undefined)?.method === "POST") as [
    string,
    RequestInit,
  ];
  return [url, init.body as FormData, init.headers as Record<string, string>];
}

describe("OrganizationFormPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  it("renders the create form from the API without a representative picker", async () => {
    stubApi(detailPayload());
    const wrapper = await mountPage(createBootstrap);

    expect(wrapper.text()).toContain("Create an organization profile only if you are an employee");
    expect((wrapper.get("#id_name").element as HTMLInputElement).value).toBe("Acme");
    expect(wrapper.get("#id_website").attributes("type")).toBe("url");
    expect(wrapper.get("#id_business_contact_email").attributes("type")).toBe("email");
    expect(wrapper.find('select[name="representative"]').exists()).toBe(false);
    expect(wrapper.get('[data-contact-tab="business"]').classes()).toContain("active");
    expect(wrapper.get('button[type="submit"]').text()).toBe("Create");
    expect(wrapper.get('a[href="/privacy-policy/"]').text()).toBe("AlmaLinux OS Foundation Privacy Policy");
  });

  it("picks the country from the API's list", async () => {
    const { fetchMock } = stubApi(detailPayload(), { status: 200, body: { ok: true, id: 7 } });
    const wrapper = await mountPage(editBootstrap);
    const country = wrapper.get<HTMLSelectElement>('select[name="country_code"]');

    expect(wrapper.get('label[for="id_country_code"]').text()).toContain("Country");
    expect(wrapper.text()).not.toContain("2-letter ISO country code");
    expect(country.element.value).toBe("US");
    expect(country.get("option:checked").text()).toBe("United States - US");
    await country.setValue("CA");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(postedForm(fetchMock)[1].get("country_code")).toBe("CA");
  });

  it("sends a creator who becomes the representative on to request a membership", async () => {
    const { fetchMock, assign } = stubApi(detailPayload(), { status: 200, body: { ok: true, id: 12, is_representative: true } });
    const wrapper = await mountPage(createBootstrap);

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const [url, body, headers] = postedForm(fetchMock);
    expect(url).toBe("/api/v1/organizations/create");
    expect(headers["X-CSRFToken"]).toBe("csrf-token");
    expect(body.get("name")).toBe("Acme");
    expect(body.get("business_contact_email")).toBe("biz@acme.example");
    expect(assign).toHaveBeenCalledWith("/organization/12/membership/request/");
  });

  it("opens the organization when someone else became its representative", async () => {
    const { assign } = stubApi(detailPayload({ representative: "" }), {
      status: 200,
      body: { ok: true, id: 12, is_representative: false },
    });
    const wrapper = await mountPage(createBootstrap);

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(assign).toHaveBeenCalledWith("/organization/12/");
  });

  it("shows the API's field errors and opens the first contact tab with errors", async () => {
    const { assign } = stubApi(detailPayload(), {
      status: 400,
      body: {
        ok: false,
        errors: {
          technical_contact_email: ["Enter a valid email address."],
          country_code: ["Enter a valid 2-letter ISO country code."],
          __all__: ["Something is off."],
        },
      },
    });
    const wrapper = await mountPage(createBootstrap);

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(assign).not.toHaveBeenCalled();
    expect(wrapper.get('[role="alert"]').text()).toBe("Something is off.");
    expect(wrapper.text()).toContain("Enter a valid 2-letter ISO country code.");
    expect(wrapper.get("#id_technical_contact_email").classes()).toContain("is-invalid");
    expect(wrapper.get('[data-contact-tab="technical"]').classes()).toEqual(expect.arrayContaining(["active", "alx-tab-error"]));
    expect(wrapper.get('[data-contact-tab="business"]').classes()).not.toContain("alx-tab-error");
    expect(wrapper.get('[data-contact-pane="technical"]').classes()).toContain("show");
  });

  it("marks a field again when its new value is refused too", async () => {
    stubApi(detailPayload(), { status: 400, body: { ok: false, errors: { country_code: ["Enter a valid 2-letter ISO country code."] } } });
    const wrapper = await mountPage(createBootstrap);
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    const country = wrapper.get("#id_country_code");

    await country.setValue("CA");
    expect(country.classes()).not.toContain("is-invalid");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(country.classes()).toContain("is-invalid");
  });

  it("shows why the API refused the submission", async () => {
    stubApi(detailPayload(), { status: 403, body: { ok: false, error: "You already represent an organization." } });
    const wrapper = await mountPage(createBootstrap);

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("You already represent an organization.");
    expect(wrapper.get('button[type="submit"]').attributes("disabled")).toBeUndefined();
  });

  it("marks a required field as soon as it is left empty", async () => {
    stubApi(detailPayload());
    const wrapper = await mountPage(createBootstrap);
    const name = wrapper.get("#id_name");

    await name.setValue("");
    await name.trigger("focusout");

    expect(name.classes()).toContain("is-invalid");
  });

  it("shows the contact tab that is clicked", async () => {
    stubApi(detailPayload({ representative: "bob" }));
    const wrapper = await mountPage(editBootstrap);
    const shownPane = () => wrapper.findAll("[data-contact-pane].active").map((pane) => pane.attributes("data-contact-pane"));

    await wrapper.get('[data-contact-tab="technical"]').trigger("click");
    expect(shownPane()).toEqual(["technical"]);
    expect(wrapper.get('[data-contact-tab="technical"]').attributes("aria-selected")).toBe("true");

    await wrapper.get('[data-contact-tab="representative"]').trigger("click");
    expect(shownPane()).toEqual(["representative"]);
  });

  it("opens the tab holding the first field the browser rejects instead of submitting", async () => {
    const { fetchMock } = stubApi(detailPayload());
    const wrapper = await mountPage(createBootstrap);

    await wrapper.get("#id_technical_contact_email").setValue("not-an-email");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(wrapper.get("#id_technical_contact_email").classes()).toContain("is-invalid");
    expect(wrapper.get("#id_technical_contact_name").classes()).not.toContain("is-invalid");
    expect(wrapper.get('[data-contact-tab="technical"]').classes()).toEqual(expect.arrayContaining(["active", "alx-tab-error"]));
    expect(document.activeElement?.id).toBe("id_technical_contact_email");
  });

  it("starts on the representative tab with the current representative for membership admins", async () => {
    stubApi(detailPayload({ representative: "bob" }), { status: 200, body: { ok: true, id: 7 } });
    const select2 = vi.fn();
    const jquery = Object.assign(vi.fn(() => ({ select2 })), { fn: { select2 } });
    vi.stubGlobal("jQuery", jquery);
    const wrapper = await mountPage(editBootstrap);

    const select = wrapper.get<HTMLSelectElement>('select[name="representative"]');
    expect(select.element.value).toBe("bob");
    expect(select.get("option:checked").text()).toBe("Bob Example (bob)");
    expect(wrapper.get('[data-contact-tab="representative"]').classes()).toContain("active");
    expect(jquery).toHaveBeenCalledWith(select.element);
    expect(select2).toHaveBeenCalledWith(
      expect.objectContaining({ ajax: expect.objectContaining({ url: "/api/v1/organizations/representatives/search?organization_id=7" }) }),
    );
    // The API returns users as data; the page builds select2's options from them.
    const { ajax } = select2.mock.calls[0][0] as { ajax: { processResults: (data: unknown) => unknown } };
    expect(
      ajax.processResults({
        users: [
          { username: "carol", full_name: "Carol Example", represented_organization_name: "Wave 4 Org" },
          { username: "dan", full_name: "", represented_organization_name: "" },
        ],
      }),
    ).toEqual({
      results: [
        {
          id: "carol",
          text: "Carol Example (carol)",
          disabled: true,
          note: "Already represents Wave 4 Org. One person can represent one organization.",
        },
        { id: "dan", text: "dan" },
      ],
    });
    expect(wrapper.get('button[type="submit"]').text()).toBe("Save");
    expect(wrapper.text()).not.toContain("Create an organization profile only");
  });

  it("saves an edit and returns to the organization", async () => {
    const { fetchMock, assign } = stubApi(detailPayload({ representative: "bob" }), { status: 200, body: { ok: true, id: 7 } });
    const wrapper = await mountPage(editBootstrap);

    await wrapper.get("#id_billing_notes").setValue("PO: 123");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const [url, body] = postedForm(fetchMock);
    expect(url).toBe("/api/v1/organizations/7/edit");
    expect(body.get("billing_notes")).toBe("PO: 123");
    expect(body.get("representative")).toBe("bob");
    expect(body.get("initial-representative")).toBe("bob");
    expect(assign).toHaveBeenCalledWith("/organization/7/");
  });

  it("sends the representative the page was loaded with next to a changed pick", async () => {
    const { fetchMock } = stubApi(detailPayload({ representative: "bob" }), { status: 200, body: { ok: true, id: 7 } });
    const wrapper = await mountPage(editBootstrap);

    const select = wrapper.get<HTMLSelectElement>('select[name="representative"]');
    select.element.add(new Option("carol", "carol", true, true));
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const [, body] = postedForm(fetchMock);
    expect(body.get("representative")).toBe("carol");
    expect(body.get("initial-representative")).toBe("bob");
  });

  it.each([
    [5 * 1024 * 1024, "up to 5 MB"],
    [1536 * 1024, "up to 1.5 MB"],
    [512 * 1024, "up to 512 KB"],
  ])("says which files the logo upload takes, from the server's limit of %i bytes", async (maxBytes, limit) => {
    stubApi({ ...detailPayload(), logo_max_bytes: maxBytes });
    const wrapper = await mountPage(createBootstrap);

    expect(wrapper.text()).toContain(
      `Shown on this site, on your organization's page and in the list. PNG, JPEG, GIF or WebP, ${limit}, at most 1024 x 1024 pixels, or the same area in another shape.`,
    );
  });

  it("says the logo's limit in pixels, and only promises a creator the role who can't give it away", async () => {
    stubApi({ ...detailPayload(), logo_max_pixels: 640 * 640 });
    const own = await mountPage(createBootstrap);
    expect(own.text()).toContain("at most 640 x 640 pixels, or the same area in another shape.");
    expect(own.text()).toContain("You will be listed as the initial representative.");
    own.unmount();

    stubApi(detailPayload({ representative: "" }));
    const picking = await mountPage({ ...createBootstrap, representativeSearchUrl: editBootstrap.representativeSearchUrl });
    expect(picking.text()).not.toContain("You will be listed as the initial representative.");
  });

  it("shows the current uploaded logo", async () => {
    stubApi(detailPayload({ logoUrl: "/media/organizations/logos/7.png" }));
    const wrapper = await mountPage(editBootstrap);

    expect(wrapper.get("img").attributes("src")).toBe("/media/organizations/logos/7.png");
    expect(wrapper.get('a[href="/media/organizations/logos/7.png"]').text()).toBe("View current uploaded logo");
  });

  it("shows why the form could not be loaded", async () => {
    stubApi({ ok: false, error: "You must sign the CoC before you can create an organization." }, undefined, 403);
    const wrapper = await mountPage(createBootstrap);

    expect(wrapper.get('[role="alert"]').text()).toBe("You must sign the CoC before you can create an organization.");
    expect(wrapper.find("form").exists()).toBe(false);
  });

  it("asks before Cancel drops an edit, and not once it is saved", async () => {
    const { assign } = stubApi(detailPayload({ representative: "bob" }), { status: 200, body: { ok: true, id: 7 } });
    const wrapper = await mountPage(editBootstrap);
    const cancel = wrapper.get('a[href="/organization/7/"]');
    const asked = async () => {
      const click = new MouseEvent("click", { bubbles: true, cancelable: true, button: 0 });
      // jsdom follows no links: keep it from trying, after the page has had its say.
      window.addEventListener("click", (event) => event.preventDefault(), { once: true });
      cancel.element.dispatchEvent(click);
      await flushPromises();
      return wrapper.find('[role="dialog"]').exists();
    };

    expect(await asked()).toBe(false);
    await wrapper.get("#id_name").setValue("Acme Corp");
    expect(await asked()).toBe(true);
    expect(wrapper.get('[role="dialog"]').text()).toContain("Your changes to Acme will be lost.");
    await wrapper.findAll("button").find((button) => button.text() === "Keep editing")!.trigger("click");

    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(assign).toHaveBeenCalledOnce();
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(false);
    window.dispatchEvent(new PageTransitionEvent("pageshow"));
  });

  it("goes to a logo the server refuses and says so beside Create", async () => {
    stubApi(detailPayload(), { status: 400, body: { ok: false, errors: { logo: ["Upload a valid image."] } } });
    const wrapper = await mountPage(createBootstrap);

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(document.activeElement?.id).toBe("id_logo");
    expect(wrapper.get('.card-footer [role="status"]').text()).toBe("Not created yet: Accounts logo needs a valid image.");
  });
});
