import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipRequestFormPage from "../MembershipRequestFormPage.vue";
import type { MembershipRequestFormBootstrap, MembershipRequestFormPayload } from "../types";

const bootstrap: MembershipRequestFormBootstrap = {
  apiUrl: "/api/v1/membership/request/detail",
  cancelUrl: "/user/alice/",
  submitUrl: "/api/v1/membership/request/submit",
  privacyPolicyUrl: "/privacy-policy/",
};

const formPayload: MembershipRequestFormPayload = {
    organization: null,
    noTypesAvailable: false,
    blockingRequests: [],
    prefillTypeUnavailableName: null,
    form: {
      isBound: false,
      nonFieldErrors: [],
      fields: [
        {
          name: "membership_type",
          id: "id_membership_type",
          label: "Membership type",
          widget: "select",
          value: "individual",
          required: true,
          disabled: false,
          helpText: "",
          errors: [],
          attrs: { class: "form-control w-100" },
          optionGroups: [
            {
              label: null,
              options: [
                { value: "individual", label: "Individual", selected: true, disabled: false, category: "individual" },
                { value: "mirror", label: "Mirror", selected: false, disabled: false, category: "mirror" },
              ],
            },
          ],
        },
        {
          name: "q_contributions",
          id: "id_q_contributions",
          label: "Please provide a summary of your contributions to the AlmaLinux Community, including links if appropriate.",
          widget: "textarea",
          value: "",
          required: false,
          disabled: false,
          helpText: "",
          errors: [],
          attrs: { class: "form-control w-100", rows: "6", spellcheck: "true" },
          optionGroups: [],
        },
        {
          name: "q_domain",
          id: "id_q_domain",
          label: "Domain name of the mirror",
          widget: "text",
          value: "",
          required: false,
          disabled: false,
          helpText: "",
          errors: [],
          attrs: { class: "form-control w-100", inputmode: "url", autocomplete: "url" },
          optionGroups: [],
        },
        {
          name: "q_pull_request",
          id: "id_q_pull_request",
          label: "Please provide a link to your pull request on https://github.com/AlmaLinux/mirrors/",
          widget: "text",
          value: "",
          required: false,
          disabled: false,
          helpText: "",
          errors: [],
          attrs: { class: "form-control w-100" },
          optionGroups: [],
        },
        {
          name: "q_sponsorship_details",
          id: "id_q_sponsorship_details",
          label: "Please describe your organization's sponsorship goals and planned community participation.",
          widget: "textarea",
          value: "",
          required: false,
          disabled: false,
          helpText: "",
          errors: [],
          attrs: { class: "form-control w-100", rows: "4", spellcheck: "true" },
          optionGroups: [],
        },
      ],
    },
};

// The form-detail API's wire shape for a payload.
function apiPayload(payload: MembershipRequestFormPayload): object {
  return {
    organization: payload.organization,
    no_types_available: payload.noTypesAvailable,
    blocking_requests: payload.blockingRequests.map(({ membershipTypeName, ...entry }) => ({ ...entry, membership_type_name: membershipTypeName })),
    prefill_type_unavailable_name: payload.prefillTypeUnavailableName,
    form: {
      is_bound: payload.form.isBound,
      non_field_errors: payload.form.nonFieldErrors,
      fields: payload.form.fields.map(({ helpText, optionGroups, ...field }) => ({
        ...field,
        help_text: helpText,
        option_groups: optionGroups,
      })),
    },
  };
}

// Serves the form, then each queued submit response in turn.
function stubFetch(payload: MembershipRequestFormPayload, ...submitResponses: Array<[number, object]>) {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method !== "POST") {
      return new Response(JSON.stringify(apiPayload(payload)));
    }
    const [status, body] = submitResponses.shift()!;
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function mountPage(
  payload: MembershipRequestFormPayload = formPayload,
  overrides: Partial<MembershipRequestFormBootstrap> = {},
  ...submitResponses: Array<[number, object]>
) {
  const fetchMock = stubFetch(payload, ...submitResponses);
  const wrapper = mount(MembershipRequestFormPage, {
    props: { bootstrap: { ...bootstrap, ...overrides } },
  });
  await flushPromises();
  return { wrapper, fetchMock };
}

function stubLocation() {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  return assign;
}

describe("MembershipRequestFormPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  // Opens in a new tab so a half-filled form is not lost.
  function expectMembershipLevelsLink(wrapper: ReturnType<typeof mount>): void {
    const link = wrapper.get('a[href="https://almalinux.org/members/"]');
    expect(link.text()).toBe("Compare the membership levels");
    expect(link.attributes("target")).toBe("_blank");
    expect(link.attributes("rel")).toBe("noopener");
  }

  it.each([
    ["loading", () => new Promise<Response>(() => {}), "Loading membership request form..."],
    ["load error", async () => new Response("{}", { status: 500 }), "Unable to load membership request form right now."],
    ["loaded", async () => new Response(JSON.stringify(apiPayload(formPayload))), "Membership is subject to confirmation"],
  ])("leaves the page's one heading to the shell: %s", async (_state, respond, shown) => {
    vi.stubGlobal("fetch", vi.fn(respond));
    // What membership_request.html renders above the app.
    document.body.innerHTML = "<h1>Request Membership</h1>";

    const wrapper = mount(MembershipRequestFormPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();

    expect(wrapper.text()).toContain(shown);
    expect(document.querySelectorAll("h1")).toHaveLength(1);
    document.body.innerHTML = "";
  });

  it("renders the self-service create form and switches question groups by membership type", async () => {
    const { wrapper, fetchMock } = await mountPage();

    expect(fetchMock).toHaveBeenCalledWith(bootstrap.apiUrl, expect.anything());
    expect(wrapper.text()).toContain("Membership is subject to confirmation of eligibility.");
    expect(wrapper.find("form").attributes("action")).toBeUndefined();
    expect(wrapper.find('input[name="csrfmiddlewaretoken"]').exists()).toBe(false);
    expect(wrapper.find('a[href="/user/alice/"]').text()).toContain("Cancel");
    expect(wrapper.find('a[href="/privacy-policy/"]').exists()).toBe(true);
    expectMembershipLevelsLink(wrapper);
    expect(wrapper.find('[data-test="questions-individual"]').attributes("style") || "").not.toContain("display: none");
    expect(wrapper.find('[data-test="questions-mirror"]').attributes("style") || "").toContain("display: none");

    await wrapper.get("#id_membership_type").setValue("mirror");

    expect(wrapper.find('[data-test="questions-individual"]').attributes("style") || "").toContain("display: none");
    expect(wrapper.find('[data-test="questions-mirror"]').attributes("style") || "").not.toContain("display: none");
    expect(wrapper.get("#id_q_domain").attributes("required")).toBeDefined();
    expect(wrapper.get("#id_q_pull_request").attributes("required")).toBeDefined();
  });

  it.each([
    [
      "on_hold",
      "Your Individual request is waiting for your answer.",
      "The committee asked you a question. Once that is settled you can request another membership.",
      "Answer the question",
    ],
    [
      "pending",
      "Your Individual request is under review.",
      "You can request another membership once it is decided.",
      "View the request",
    ],
  ])("says that a %s request is what stands in the way", async (status, headline, explanation, action) => {
    const { wrapper } = await mountPage({
      ...formPayload,
      noTypesAvailable: true,
      blockingRequests: [{ id: 5, status, membershipTypeName: "Individual" }],
    });

    const alert = wrapper.get(".alert-warning");
    expect(alert.text()).toContain(headline);
    expect(alert.text()).toContain(explanation);
    expect(wrapper.get('a[href="/membership/request/5/"]').text()).toBe(action);
    expect(wrapper.get('a[href="/user/alice/"]').text()).toBe("Back to your profile");
    expect(wrapper.text()).not.toContain("Thank you for your support");
  });

  it("renders the no-types-available state from the raw payload", async () => {
    const { wrapper } = await mountPage({
      organization: null,
      noTypesAvailable: true,
      blockingRequests: [],
      prefillTypeUnavailableName: null,
      form: {
        isBound: false,
        nonFieldErrors: [],
        fields: [],
      },
    });

    expect(wrapper.text()).toContain("Thank you for your support of AlmaLinux!");
    expect(wrapper.text()).toContain("there are no additional memberships available for you to apply for at this time.");
    expect(wrapper.find('a[href="/user/alice/"]').text()).toContain("Back to your profile");
  });

  it("shows why the API refused to load the form", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Sign the CoC first." }), { status: 403 })),
    );
    const wrapper = mount(MembershipRequestFormPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Sign the CoC first.");
  });

  it("renders the organization-specific sponsorship prefill from raw payload data", async () => {
    const { wrapper } = await mountPage(
      {
        organization: { id: 7, name: "Acme Org" },
        noTypesAvailable: false,
        blockingRequests: [],
        prefillTypeUnavailableName: null,
        form: {
          isBound: false,
          nonFieldErrors: [],
          fields: [
            {
              ...formPayload.form.fields[0],
              value: "silver",
              optionGroups: [
                {
                  label: null,
                  options: [
                    { value: "mirror", label: "Mirror", selected: false, disabled: false, category: "mirror" },
                  ],
                },
                {
                  label: "Sponsorship",
                  options: [
                    { value: "silver", label: "Silver Sponsor Member", selected: true, disabled: false, category: "sponsorship" },
                  ],
                },
              ],
            },
            ...formPayload.form.fields.slice(1),
          ],
        },
      },
      { cancelUrl: "/organization/7/", submitUrl: "/api/v1/organizations/7/membership/request/submit" },
    );

    expectMembershipLevelsLink(wrapper);
    expect(wrapper.find('[data-test="questions-sponsorship"]').attributes("style") || "").not.toContain("display: none");
    expect(wrapper.get("#id_q_sponsorship_details").attributes("required")).toBeDefined();
  });

  it("submits through the API and opens the new request", async () => {
    const assign = stubLocation();
    const { wrapper, fetchMock } = await mountPage(formPayload, {}, [200, { ok: true, id: 42 }]);

    await wrapper.get("#id_q_contributions").setValue("Packaging work");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const [url, init] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/membership/request/submit");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    const body = Object.fromEntries((init.body as FormData).entries());
    expect(body).toMatchObject({ membership_type: "individual", q_contributions: "Packaging work" });
    expect(assign).toHaveBeenCalledWith("/membership/request/42/");
  });

  it("does not submit a form that fails client-side validation", async () => {
    const assign = stubLocation();
    const { wrapper, fetchMock } = await mountPage();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(assign).not.toHaveBeenCalled();
  });

  it("marks a required question as soon as it is left empty", async () => {
    const { wrapper } = await mountPage();
    const question = wrapper.get("#id_q_contributions");

    await question.trigger("focusout");

    expect(question.classes()).toContain("is-invalid");
  });

  it("shows the API's field and form errors without leaving the page", async () => {
    const assign = stubLocation();
    const { wrapper } = await mountPage(formPayload, {}, [400, {
      ok: false,
      errors: { q_contributions: ["This field is required."], __all__: ["Invalid membership type."] },
    }]);

    await wrapper.get("#id_q_contributions").setValue("Packaging work");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(assign).not.toHaveBeenCalled();
    expect(wrapper.get('[role="alert"]').text()).toBe("Invalid membership type.");
    expect(wrapper.get('[data-test="questions-individual"] .invalid-feedback').text()).toBe("This field is required.");
    expect(wrapper.get("#id_q_contributions").classes()).toContain("is-invalid");
    expect(wrapper.get("#id_membership_type").classes()).not.toContain("is-invalid");
  });

  it("marks a field again when its new value is refused too", async () => {
    stubLocation();
    const refusal: [number, object] = [400, { ok: false, errors: { q_contributions: ["Too short."] } }];
    const { wrapper } = await mountPage(formPayload, {}, refusal, refusal);
    const contributions = wrapper.get("#id_q_contributions");
    await contributions.setValue("Work");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    await contributions.setValue("More work");
    expect(contributions.classes()).not.toContain("is-invalid");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(contributions.classes()).toContain("is-invalid");
  });

  it("links to the request already pending in the category", async () => {
    const assign = stubLocation();
    const { wrapper } = await mountPage(formPayload, {}, [409, {
      ok: false,
      error: "A membership request is already pending for that category.",
      existing_request_id: 5,
    }]);

    await wrapper.get("#id_q_contributions").setValue("Packaging work");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(assign).not.toHaveBeenCalled();
    const alert = wrapper.get('[role="alert"]');
    expect(alert.text()).toContain("A membership request is already pending for that category.");
    expect(alert.get('a[href="/membership/request/5/"]').text()).toBe("View the pending request");
  });

  async function fillMirrorRequest(domain: string, pullRequest: string) {
    stubLocation();
    const mounted = await mountPage(formPayload, {}, [200, { ok: true, id: 42 }]);
    await mounted.wrapper.get("#id_membership_type").setValue("mirror");
    await mounted.wrapper.get("#id_q_domain").setValue(domain);
    await mounted.wrapper.get("#id_q_pull_request").setValue(pullRequest);
    return mounted;
  }

  const PULL_REQUEST = "https://github.com/AlmaLinux/mirrors/pull/620";

  it.each([
    ["q_domain", "mirror.example.org", PULL_REQUEST, ""],
    ["q_domain", "https://mirror.example.org/almalinux", PULL_REQUEST, ""],
    ["q_domain", "ftp://mirror.example.org", PULL_REQUEST, "Enter a valid http(s) URL."],
    ["q_domain", "https://", PULL_REQUEST, "Enter a valid http(s) URL."],
    ["q_domain", "localhost", PULL_REQUEST, "Enter a valid domain name."],
    ["q_domain", "mirror example.org", PULL_REQUEST, "Enter a valid domain name."],
    ["q_pull_request", "mirror.example.org", "pull request 620", "Enter a valid http(s) URL."],
    ["q_pull_request", "mirror.example.org", "ftp://github.com/AlmaLinux/mirrors", "Enter a valid http(s) URL."],
  ])("checks %s before sending: %s, %s", async (field, domain, pullRequest, message) => {
    const { wrapper, fetchMock } = await fillMirrorRequest(domain, pullRequest);

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const input = wrapper.get<HTMLInputElement>(`#id_${field}`);
    expect(input.element.validationMessage).toBe(message);
    expect(input.classes().includes("is-invalid")).toBe(message !== "");
    expect(fetchMock).toHaveBeenCalledTimes(message ? 1 : 2);
  });

  it("does not hold a hidden mirror answer against another membership type", async () => {
    const { wrapper, fetchMock } = await fillMirrorRequest("localhost", "nonsense");
    await wrapper.get("form").trigger("submit");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await wrapper.get("#id_membership_type").setValue("individual");
    await wrapper.get("#id_q_contributions").setValue("Packaging work");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("sends only the chosen type's questions, keeping the other answers on the page", async () => {
    const { wrapper, fetchMock } = await fillMirrorRequest("not a domain", "nonsense");

    await wrapper.get("#id_membership_type").setValue("individual");
    await wrapper.get("#id_q_contributions").setValue("Packaging work");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const [, init] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect([...(init.body as FormData).keys()]).toEqual(["membership_type", "q_contributions"]);

    await wrapper.get("#id_membership_type").setValue("mirror");
    expect(wrapper.get<HTMLInputElement>("#id_q_domain").element.value).toBe("not a domain");
  });

  it("shows at the top what the API refuses on a field that is not on view", async () => {
    stubLocation();
    stubFetch(formPayload, [400, { ok: false, errors: { q_domain: ["Enter a valid domain name."], gone: ["No longer asked."] } }]);
    const wrapper = mount(MembershipRequestFormPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();

    await wrapper.get("#id_q_contributions").setValue("Packaging work");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const alert = wrapper.get('[role="alert"]');
    expect(alert.text()).toContain("Enter a valid domain name.");
    expect(alert.text()).toContain("No longer asked.");
    wrapper.unmount();
  });

  it("says which held membership the link asked for", async () => {
    const { wrapper } = await mountPage({ ...formPayload, prefillTypeUnavailableName: "Contributor" });

    expect(wrapper.get(".alert-info").text()).toContain("You already hold an active Contributor membership.");
  });

  it("preserves backend widget attrs on rendered controls", async () => {
    const { wrapper } = await mountPage();

    expect(wrapper.get("#id_q_contributions").attributes("spellcheck")).toBe("true");

    await wrapper.get("#id_membership_type").setValue("mirror");

    expect(wrapper.get("#id_q_domain").attributes("inputmode")).toBe("url");
    expect(wrapper.get("#id_q_domain").attributes("autocomplete")).toBe("url");
  });

  it("names the refused answer beside Submit request", async () => {
    const { wrapper } = await mountPage(formPayload, {}, [400, { ok: false, errors: { q_contributions: ["Too short."] } }]);

    await wrapper.get("#id_q_contributions").setValue("Work");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get('[role="status"]').text()).toBe(
      "Not submitted yet: Please provide a summary of your contributions to the AlmaLinux Community, including links if appropriate: Too short.",
    );
  });
});