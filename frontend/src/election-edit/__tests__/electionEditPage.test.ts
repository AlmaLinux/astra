import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import ElectionEditPage from "../ElectionEditPage.vue";
import { eligibilityCutoffDate, type ElectionEditBootstrap, type ElectionEditPayload } from "../types";

const editBootstrap: ElectionEditBootstrap = {
  apiUrl: "/api/v1/elections/5/edit",
  saveApiUrl: "/api/v1/elections/5/edit/save",
  deleteApiUrl: "/api/v1/elections/5/delete",
  eligibleUsersSearchApiUrl: "/api/v1/elections/5/eligible-users/search",
  nominationUsersSearchApiUrl: "/api/v1/elections/5/nomination-users/search",
  groupsSearchApiUrl: "/api/v1/elections/eligible-groups/search",
  emailTemplateApiUrl: "/api/v1/elections/5/credential-email-template",
  emailPreviewApiUrl: "/api/v1/elections/5/email/render-preview",
  templateSaveUrlTemplate: "/api/v1/email-tools/templates/__template_id__/edit",
  templateSaveAsUrl: "/api/v1/email-tools/templates/create",
  startApiUrl: "/api/v1/elections/5/start",
  startPreviewApiUrl: "/api/v1/elections/5/start-preview",
  startProgressApiUrl: "/api/v1/elections/5/mail-progress?kind=start",
  autoStartApiUrl: "/api/v1/elections/5/auto-start",
  editUrlTemplate: "/elections/__election_id__/edit/",
  electionsUrl: "/elections/",
};

const createBootstrap: ElectionEditBootstrap = {
  ...editBootstrap,
  apiUrl: "/api/v1/elections/0/edit",
  saveApiUrl: "/api/v1/elections/0/edit/save",
  deleteApiUrl: null,
  emailTemplateApiUrl: "/api/v1/elections/0/credential-email-template",
  startApiUrl: null,
  startPreviewApiUrl: null,
  startProgressApiUrl: null,
  autoStartApiUrl: null,
};

function editPayload(overrides: Partial<ElectionEditPayload> = {}): ElectionEditPayload {
  return {
    ok: true,
    election: {
      id: 5,
      name: "Board election",
      description: "",
      url: "",
      start_datetime: "2026-06-04T15:42:00+00:00",
      end_datetime: "2026-06-11T15:42:00+00:00",
      number_of_seats: 3,
      quorum: 10,
      eligible_group_cn: "",
      auto_start_enabled: false,
    },
    candidates: [
      {
        id: 11,
        freeipa_username: "alice",
        full_name: "Alice A",
        nominated_by: "org:3",
        nominator_kind: "organization",
        nominator_name: "Acme",
        description: "Blurb",
        url: "",
      },
    ],
    exclusion_groups: [{ id: 21, name: "Acme staff", max_elected: 1, candidate_usernames: ["alice"] }],
    min_membership_age_days: 1,
    problems: {},
    ...overrides,
  };
}

const emailPayload = {
  subject: "Saved subject",
  html_content: "<p>Saved</p>",
  text_content: "Saved",
  variables: [{ name: "election_name", example: "Board election" }],
  template_options: [{ id: 1, name: "default" }, { id: 2, name: "other" }],
  selected_template_id: 1,
};

type Route = (url: string, init?: RequestInit) => { status?: number; body: unknown } | undefined;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/** A fetch mock answering the editor's loads, with per-test overrides tried first. */
function stubFetch(bootstrap: ElectionEditBootstrap, payload: ElectionEditPayload, route?: Route) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const custom = route?.(url, init);
    if (custom !== undefined) {
      return json(custom.body, custom.status ?? 200);
    }
    if (url === bootstrap.apiUrl) {
      return json(payload);
    }
    if (url === bootstrap.emailTemplateApiUrl) {
      return json(emailPayload);
    }
    if (url.startsWith(bootstrap.eligibleUsersSearchApiUrl) && url.includes("count_only=1")) {
      return json({ count: 7 });
    }
    if (url === bootstrap.emailPreviewApiUrl) {
      return json({ subject: "", html: "<p>Rendered</p>", text: "Rendered" });
    }
    return json({ ok: false, error: `unexpected ${url}` }, 500);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function mountPage(bootstrap: ElectionEditBootstrap): Promise<VueWrapper> {
  const wrapper = mount(ElectionEditPage, { props: { bootstrap }, attachTo: document.body });
  await flushPromises();
  return wrapper;
}

function formData(wrapper: VueWrapper): FormData {
  return new FormData(wrapper.get("form#election-edit-form").element as HTMLFormElement);
}

function postedBody(fetchMock: ReturnType<typeof stubFetch>, url: string): FormData {
  const call = fetchMock.mock.calls.find(([input, init]) => String(input) === url && init?.method === "POST");
  return call![1]!.body as FormData;
}

async function pickOption(select: HTMLSelectElement, value: string, label: string): Promise<void> {
  select.append(new Option(label, value));
  select.value = value;
  select.dispatchEvent(new Event("change", { bubbles: true }));
  await flushPromises();
}

describe("ElectionEditPage", () => {
  let wrapper: VueWrapper | null = null;

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  afterEach(() => {
    wrapper?.unmount();
    wrapper = null;
    vi.unstubAllGlobals();
  });

  it("renders the saved draft, its candidates and groups, and the eligible member count", async () => {
    const fetchMock = stubFetch(editBootstrap, editPayload());
    wrapper = await mountPage(editBootstrap);

    expect((wrapper.get("#id_name").element as HTMLInputElement).value).toBe("Board election");
    // Worded as in the elections list.
    expect(wrapper.get(".card-header .badge").text()).toBe("Draft");
    expect((wrapper.get("#id_start_datetime").element as HTMLInputElement).value).toBe("2026-06-04T15:42");
    expect(wrapper.get("[data-election-edit-start-cutoff-help]").text()).toBe("Eligibility cutoff date: Jun 3, 2026, 00:00 UTC.");

    const candidate = wrapper.get('select[name="candidates-0-freeipa_username"]').element as HTMLSelectElement;
    expect(candidate.value).toBe("alice");
    expect(candidate.selectedOptions[0]?.textContent).toBe("Alice A (alice)");
    expect(candidate.dataset.ajaxUrl).toBe(editBootstrap.eligibleUsersSearchApiUrl);
    const nominator = wrapper.get('select[name="candidates-0-nominated_by"]').element as HTMLSelectElement;
    expect(nominator.selectedOptions[0]?.textContent).toBe("Acme (organization)");

    const group = wrapper.get('select[name="groups-0-candidate_usernames"]').element as HTMLSelectElement;
    expect(Array.from(group.selectedOptions, (option) => option.value)).toEqual(["alice"]);

    expect(wrapper.get(".js-eligible-voters-count").text()).toBe("7");
    const countCall = fetchMock.mock.calls.map(([input]) => String(input)).find((url) => url.includes("count_only=1"));
    expect(countCall).toContain("start_datetime=2026-06-04T15%3A42");
    expect(countCall).toContain("eligible_group_cn=");

    // The compose card shows the saved email, previewed with the draft's own details.
    expect((wrapper.get("#id_subject").element as HTMLInputElement).value).toBe("Saved subject");
    // The editor itself loads lazily (see codeEditorField.test.ts); its field already carries the content.
    expect((wrapper.get("input[name='html_content']").element as HTMLInputElement).value).toBe("<p>Saved</p>");
    expect((wrapper.get('select[name="email_template_id"]').element as HTMLSelectElement).value).toBe("1");
    const preview = postedBody(fetchMock, editBootstrap.emailPreviewApiUrl);
    expect(preview.get("subject")).toBe("Saved subject");
    expect(preview.get("name")).toBe("Board election");
    expect(preview.get("start_datetime")).toBe("2026-06-04T15:42");
    expect(wrapper.get("iframe[title='Rendered HTML preview']").attributes("srcdoc")).toContain("<p>Rendered</p>");
    expect(wrapper.find("[data-election-start-automation-vue-root]").exists()).toBe(true);
  });

  it("shows the API's error when the election can no longer be edited", async () => {
    stubFetch(editBootstrap, editPayload(), (url) => (url === editBootstrap.apiUrl
      ? { status: 400, body: { ok: false, error: "Only draft elections can be edited." } }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    expect(wrapper.get(".alert-danger").text()).toBe("Only draft elections can be edited.");
    expect(wrapper.find("form").exists()).toBe(false);
  });

  it("numbers formset rows for Django: saved rows first, removed saved rows flagged, removed new rows dropped", async () => {
    stubFetch(editBootstrap, editPayload());
    wrapper = await mountPage(editBootstrap);

    await wrapper.get("#candidates-add-row").trigger("click");
    await wrapper.get("#candidates-add-row").trigger("click");
    let data = formData(wrapper);
    expect(data.get("candidates-TOTAL_FORMS")).toBe("3");
    expect(data.get("candidates-INITIAL_FORMS")).toBe("1");
    expect(data.get("candidates-0-id")).toBe("11");
    expect(data.get("candidates-2-id")).toBe("");

    const removeButtons = wrapper.findAll("#candidates-formset-body .election-edit-remove-row");
    await removeButtons[1]!.trigger("click");
    await removeButtons[0]!.trigger("click");
    data = formData(wrapper);
    expect(data.get("candidates-TOTAL_FORMS")).toBe("2");
    expect(data.get("candidates-0-DELETE")).toBe("on");
    expect(data.get("candidates-1-DELETE")).toBe("");
    expect((wrapper.findAll(".candidate-form-row")[0]!.element as HTMLElement).style.display).toBe("none");

    // A removed candidate can no longer be part of an exclusion group.
    const group = wrapper.get('select[name="groups-0-candidate_usernames"]').element as HTMLSelectElement;
    expect(Array.from(group.options, (option) => option.value)).toEqual([]);
    expect(data.getAll("groups-0-candidate_usernames")).toEqual([]);
  });

  it("offers picked candidates to exclusion groups and clears a nominator who is the candidate", async () => {
    stubFetch(editBootstrap, editPayload({ candidates: [], exclusion_groups: [] }));
    wrapper = await mountPage(editBootstrap);

    await wrapper.get("#candidates-add-row").trigger("click");
    await wrapper.get("#groups-add-row").trigger("click");
    const nominator = wrapper.get('select[name="candidates-0-nominated_by"]').element as HTMLSelectElement;
    await pickOption(nominator, "Bob", "Bob B (Bob)");
    const candidate = wrapper.get('select[name="candidates-0-freeipa_username"]').element as HTMLSelectElement;
    await pickOption(candidate, "bob", "Bob B (bob)");

    expect(nominator.value).toBe("");
    const group = wrapper.get('select[name="groups-0-candidate_usernames"]').element as HTMLSelectElement;
    expect(Array.from(group.options, (option) => [option.value, option.textContent])).toEqual([["bob", "Bob B (bob)"]]);
  });

  it("recounts eligible members and drops candidates outside a newly picked eligible group", async () => {
    const fetchMock = stubFetch(editBootstrap, editPayload({ exclusion_groups: [] }), (url) => {
      if (url.includes("count_only=1") && url.includes("eligible_group_cn=board")) {
        return { body: { count: 2 } };
      }
      if (url.includes("q=alice")) {
        return { body: { users: [{ username: "alicia", full_name: "" }] } };
      }
      return undefined;
    });
    wrapper = await mountPage(editBootstrap);

    const groupSelect = wrapper.get("#id_eligible_group_cn").element as HTMLSelectElement;
    await pickOption(groupSelect, "board", "board");

    expect(wrapper.get(".js-eligible-voters-count").text()).toBe("2");
    expect((wrapper.get('select[name="candidates-0-freeipa_username"]').element as HTMLSelectElement).value).toBe("");
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("q=alice") && String(input).includes("eligible_group_cn=board"))).toBe(true);
  });

  it("saves an existing draft in place: posts the form, reloads the editor and resets the compose baseline", async () => {
    let saved = false;
    const fetchMock = stubFetch(editBootstrap, editPayload(), (url, init) => {
      if (url === editBootstrap.saveApiUrl && init?.method === "POST") {
        saved = true;
        return { body: { ok: true, election: { id: 5 } } };
      }
      if (url === editBootstrap.apiUrl && saved) {
        return { body: editPayload({ election: { ...editPayload().election, name: "Renamed" } }) };
      }
      return undefined;
    });
    wrapper = await mountPage(editBootstrap);

    await wrapper.get("#id_name").setValue("Renamed");
    await wrapper.get("#id_subject").setValue("Edited subject");
    expect(wrapper.get("[data-compose-unsaved-badge]").classes()).not.toContain("d-none");
    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();

    const body = postedBody(fetchMock, editBootstrap.saveApiUrl);
    expect(body.get("name")).toBe("Renamed");
    expect(body.get("email_template_id")).toBe("1");
    expect(body.get("email_save_mode")).toBe("");
    expect(body.get("subject")).toBe("Edited subject");
    expect(body.get("html_content")).toBe("<p>Saved</p>");
    expect(wrapper.get(".alert-success").text()).toBe("Draft saved.");
    expect((wrapper.get("#id_name").element as HTMLInputElement).value).toBe("Renamed");
    // The reloaded editor shows the email as saved: its template selected, nothing unsaved.
    expect((wrapper.get('select[name="email_template_id"]').element as HTMLSelectElement).value).toBe("1");
    expect((wrapper.get("#id_subject").element as HTMLInputElement).value).toBe("Saved subject");
    expect(wrapper.get("[data-compose-unsaved-badge]").classes()).toContain("d-none");
  });

  it("opens the new draft's editor after the first save", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    stubFetch(createBootstrap, editPayload({
      election: { ...editPayload().election, id: null, name: "", start_datetime: null, end_datetime: null },
      candidates: [],
      exclusion_groups: [],
    }), (url, init) => (url === createBootstrap.saveApiUrl && init?.method === "POST"
      ? { body: { ok: true, election: { id: 9 } } }
      : undefined));
    wrapper = await mountPage(createBootstrap);

    expect(wrapper.text()).toContain("Save the draft to enable starting the election.");
    expect(wrapper.find("[data-election-start-automation-vue-root]").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("Delete Draft");

    // The browser checks the required fields first: an empty draft posts nothing.
    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();
    expect(assign).not.toHaveBeenCalled();
    expect(wrapper.get("#id_name").classes()).toContain("is-invalid");
    expect(wrapper.get("#id_description").classes()).not.toContain("is-invalid");
    expect(wrapper.get("label[for='id_name']").text()).toContain("Required");

    await wrapper.get("#id_name").setValue("Board election");
    await wrapper.get("#id_start_datetime").setValue("2026-05-01T10:00");
    await wrapper.get("#id_end_datetime").setValue("2026-05-08T10:00");
    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();

    // The new page is told what happened, to say it itself (see the next test).
    expect(assign).toHaveBeenCalledWith("/elections/9/edit/#saved=");
  });

  it("says a first save once, and a later save replaces that message", async () => {
    window.history.replaceState(null, "", "/elections/9/edit/#saved");
    const scroll = watchScroll();
    stubFetch(editBootstrap, editPayload(), savingRoute);
    wrapper = await mountPage(editBootstrap);
    const said = () => wrapper!.findAll(".alert-success").map((alert) => alert.text());

    expect(said()).toEqual(["Draft saved."]);
    // A reload doesn't say it again.
    expect(window.location.hash).toBe("");

    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();
    expect(said()).toEqual(["Draft saved."]);
    expectBroughtIntoView(wrapper.get(".alert-success").element, scroll);
    window.history.replaceState(null, "", "/");
  });

  it("takes an address a first save did not take to the draft's own page, unsaved there", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    stubFetch(createBootstrap, editPayload({
      election: { ...editPayload().election, id: null, name: "", start_datetime: null, end_datetime: null },
      candidates: [],
      exclusion_groups: [],
    }), (url, init) => (url === createBootstrap.saveApiUrl && init?.method === "POST"
      ? { body: { ok: true, election: { id: 5 }, problems: { url: ["Enter a valid URL."] } } }
      : undefined));
    wrapper = await mountPage(createBootstrap);
    await wrapper.get("#id_name").setValue("Board election");
    await wrapper.get("#id_start_datetime").setValue("2026-05-01T10:00");
    await wrapper.get("#id_end_datetime").setValue("2026-05-08T10:00");
    await wrapper.get("#id_url").setValue("http://nowhere");
    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();
    const destination: string = assign.mock.calls[0]![0];
    wrapper.unmount();
    vi.unstubAllGlobals();

    window.history.replaceState(null, "", destination);
    // A new page is not leaving.
    window.dispatchEvent(new Event("pageshow"));
    stubFetch(editBootstrap, editPayload());
    wrapper = await mountPage(editBootstrap);

    expect(warning().text()).toBe("Draft saved, but not the URL: enter a valid URL.");
    expect(wrapper.find(".alert-success").exists()).toBe(false);
    expect((wrapper.get("#id_url").element as HTMLInputElement).value).toBe("http://nowhere");
    expect(wrapper.get("#id_url").classes()).toContain("is-invalid");
    expect(document.activeElement).toBe(wrapper.get("#id_url").element);
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(true);
    expect(window.location.hash).toBe("");
    window.history.replaceState(null, "", "/");
  });

  it("says only the warning after a first save that can't start", async () => {
    window.history.replaceState(null, "", "/elections/9/edit/#saved");
    stubFetch(editBootstrap, editPayload({ problems: END_PROBLEM }));
    wrapper = await mountPage(editBootstrap);

    expect(wrapper.find(".alert-success").exists()).toBe(false);
    expect(warning().text()).toContain("Draft saved, but it can't start yet:");
    window.history.replaceState(null, "", "/");
  });

  it("puts save rejections on the fields and rows they belong to", async () => {
    stubFetch(editBootstrap, editPayload(), (url, init) => (url === editBootstrap.saveApiUrl && init?.method === "POST"
      ? {
        status: 400,
        body: {
          ok: false,
          errors: {
            name: ["This field is required."],
            description: ["Bad description."],
            url: ["Bad election URL."],
            number_of_seats: ["Too many seats."],
            quorum: ["Bad quorum."],
            __all__: ["End must be after start."],
          },
          candidate_errors: [{
            freeipa_username: ["User is not eligible."],
            nominated_by: ["Unknown nominator."],
            description: ["Blurb too long."],
            url: ["Bad candidate URL."],
            __all__: ["Candidate listed twice."],
          }],
          group_errors: [{
            name: ["Group name taken."],
            max_elected: ["At least one."],
            candidate_usernames: ["Pick two or more."],
            __all__: ["Duplicate group."],
          }],
        },
      }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();

    // What belongs to no field is said in the alert.
    expect(wrapper.get(".alert-danger").text()).toBe("Please correct the errors below.End must be after start.");
    expect(wrapper.get("#id_name").classes()).toContain("is-invalid");
    for (const message of ["This field is required.", "Bad description.", "Bad election URL.", "Too many seats.", "Bad quorum."]) {
      expect(wrapper.text()).toContain(message);
    }
    for (const message of ["User is not eligible.", "Unknown nominator.", "Blurb too long.", "Bad candidate URL.", "Candidate listed twice."]) {
      expect(wrapper.get("#candidates-formset-body").text()).toContain(message);
    }
    for (const message of ["Group name taken.", "At least one.", "Pick two or more.", "Duplicate group."]) {
      expect(wrapper.get("#groups-formset-body").text()).toContain(message);
    }
    // Rejected groups are shown even if the operator never opened the section.
    expect(wrapper.get("#exclusion-groups-collapse").classes()).toContain("show");
  });

  it("asks before a changed draft is left, and not for an untouched one", async () => {
    stubFetch(editBootstrap, editPayload());
    wrapper = await mountPage(editBootstrap);
    const unloadHeld = () => {
      const unload = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(unload);
      return unload.defaultPrevented;
    };

    expect(unloadHeld()).toBe(false);
    await wrapper.get("#candidates-add-row").trigger("click");
    await flushPromises();
    expect(unloadHeld()).toBe(true);
    const removes = wrapper.findAll(".candidate-form-row .election-edit-remove-row");
    await removes.at(-1)!.trigger("click");
    await flushPromises();
    expect(unloadHeld()).toBe(false);
  });

  it("goes to a candidate row that is refused and says so beside Save Draft", async () => {
    stubFetch(editBootstrap, editPayload(), (url, init) => (url === editBootstrap.saveApiUrl && init?.method === "POST"
      ? { status: 400, body: { ok: false, candidate_errors: [{ nominated_by: ["This field is required."] }] } }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();

    const nominator = wrapper.get('select[name="candidates-0-nominated_by"]');
    expect(document.activeElement).toBe(nominator.element);
    expect(document.getElementById(nominator.attributes("aria-describedby")!)!.textContent).toBe("This field is required.");
    expect(wrapper.get('[role="status"].text-danger').text()).toBe("Not saved yet: Nominated by is required.");
  });

  it("marks a field again when its new value is refused too", async () => {
    stubFetch(editBootstrap, editPayload(), (url, init) => (url === editBootstrap.saveApiUrl && init?.method === "POST"
      ? { status: 400, body: { ok: false, errors: { name: ["Name taken."], subject: ["Subject too long."] } } }
      : undefined));
    wrapper = await mountPage(editBootstrap);
    const form = wrapper.get("form#election-edit-form");
    await form.trigger("submit");
    await flushPromises();
    expect(wrapper.get("#id_subject").classes()).toContain("is-invalid");

    await wrapper.get("#id_name").setValue("Another name");
    expect(wrapper.get("#id_name").classes()).not.toContain("is-invalid");
    await form.trigger("submit");
    await flushPromises();

    expect(wrapper.get("#id_name").classes()).toContain("is-invalid");
  });

  it("asks how to save the email when the template selection changed, and posts the choice", async () => {
    const fetchMock = stubFetch(editBootstrap, editPayload(), (url, init) => (url === editBootstrap.saveApiUrl && init?.method === "POST"
      ? { body: { ok: true, election: { id: 5 } } }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    await wrapper.get('select[name="email_template_id"]').setValue("2");
    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();

    expect(wrapper.get("#edit-template-changed-modal").text()).toContain("You changed the email template selection.");
    expect(fetchMock.mock.calls.some(([input]) => String(input) === editBootstrap.saveApiUrl)).toBe(false);

    await wrapper.get("#edit-keep-existing-email-btn").trigger("click");
    await flushPromises();

    expect(wrapper.find("#edit-template-changed-modal").exists()).toBe(false);
    expect(postedBody(fetchMock, editBootstrap.saveApiUrl).get("email_save_mode")).toBe("keep_existing");
  });

  function savingRoute(url: string, init?: RequestInit) {
    return url === editBootstrap.saveApiUrl && init?.method === "POST" ? { body: { ok: true, election: { id: 5 } } } : undefined;
  }

  function saveCalls(fetchMock: ReturnType<typeof stubFetch>) {
    return fetchMock.mock.calls.filter(([input]) => String(input) === editBootstrap.saveApiUrl);
  }

  it("saves the newly selected template when the operator says so, and nothing when the question is dismissed", async () => {
    const fetchMock = stubFetch(editBootstrap, editPayload(), savingRoute);
    wrapper = await mountPage(editBootstrap);
    await wrapper.get('select[name="email_template_id"]').setValue("2");
    const form = wrapper.get("form#election-edit-form");

    for (const dismiss of ["#edit-template-changed-modal .btn-outline-secondary", "#edit-template-changed-modal .btn-close"]) {
      await form.trigger("submit");
      await wrapper.get(dismiss).trigger("click");
      expect(wrapper.find("#edit-template-changed-modal").exists()).toBe(false);
    }
    expect(saveCalls(fetchMock)).toHaveLength(0);

    await form.trigger("submit");
    await wrapper.get("#edit-save-email-btn").trigger("click");
    await flushPromises();
    expect(postedBody(fetchMock, editBootstrap.saveApiUrl).get("email_save_mode")).toBe("save");
  });

  it("saves without the template question when the draft has no template", async () => {
    const fetchMock = stubFetch(editBootstrap, editPayload(), (url, init) => (url === editBootstrap.emailTemplateApiUrl
      ? { body: { ...emailPayload, selected_template_id: null } }
      : savingRoute(url, init)));
    wrapper = await mountPage(editBootstrap);

    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();

    expect(wrapper.find("#edit-template-changed-modal").exists()).toBe(false);
    expect(saveCalls(fetchMock)).toHaveLength(1);
  });

  it("posts the draft once however often it is submitted while saving", async () => {
    const fetchMock = stubFetch(editBootstrap, editPayload(), savingRoute);
    wrapper = await mountPage(editBootstrap);
    const form = wrapper.get("form#election-edit-form");

    await form.trigger("submit");
    await form.trigger("submit");
    await flushPromises();

    expect(saveCalls(fetchMock)).toHaveLength(1);
  });

  it("shows the load error when the saved draft cannot be reloaded", async () => {
    let saved = false;
    stubFetch(editBootstrap, editPayload(), (url, init) => {
      if (savingRoute(url, init)) {
        saved = true;
        return savingRoute(url, init);
      }
      return saved && url === editBootstrap.apiUrl ? { status: 500, body: { ok: false, error: "Editor unavailable." } } : undefined;
    });
    wrapper = await mountPage(editBootstrap);

    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Editor unavailable.");
    expect(wrapper.text()).not.toContain("Draft saved.");
  });

  it("warns when eligible members cannot be counted", async () => {
    stubFetch(editBootstrap, editPayload(), (url) => (url.includes("count_only=1")
      ? { status: 503, body: { ok: false, error: "FreeIPA is unavailable." } }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    expect(wrapper.get(".alert-warning").text()).toBe("FreeIPA is unavailable.");
  });

  it.each([
    ["the search still lists them", { body: { users: [{ username: "alice", full_name: "Alice A" }] } }],
    ["the search fails", { status: 500, body: { ok: false, error: "no" } }],
  ])("keeps a candidate after the eligible group changes when %s", async (_case, answer) => {
    stubFetch(editBootstrap, editPayload(), (url) => (url.includes("q=alice") ? answer : undefined));
    wrapper = await mountPage(editBootstrap);

    await pickOption(wrapper.get("#id_eligible_group_cn").element as HTMLSelectElement, "board", "board");

    expect((wrapper.get('select[name="candidates-0-freeipa_username"]').element as HTMLSelectElement).value).toBe("alice");
  });

  it("drops a cleared candidate from exclusion groups", async () => {
    stubFetch(editBootstrap, editPayload());
    wrapper = await mountPage(editBootstrap);

    await pickOption(wrapper.get('select[name="candidates-0-freeipa_username"]').element as HTMLSelectElement, "", "");

    expect(formData(wrapper).getAll("groups-0-candidate_usernames")).toEqual([]);
  });

  it("flags a removed saved exclusion group for deletion and drops a new one", async () => {
    stubFetch(editBootstrap, editPayload());
    wrapper = await mountPage(editBootstrap);
    const toggle = wrapper.get("#exclusion-groups-toggle");
    await toggle.trigger("click");
    expect(wrapper.get("#exclusion-groups-collapse").classes()).toContain("show");
    expect(toggle.attributes("aria-expanded")).toBe("true");

    await wrapper.get("#groups-add-row").trigger("click");
    const removeButtons = wrapper.findAll("#groups-formset-body .election-edit-remove-row");
    await removeButtons[1]!.trigger("click");
    await removeButtons[0]!.trigger("click");

    const data = formData(wrapper);
    expect(data.get("groups-TOTAL_FORMS")).toBe("1");
    expect(data.get("groups-0-DELETE")).toBe("on");
  });

  it("names nominators by person or organization, falling back to the identifier of an unknown one", async () => {
    const [candidate] = editPayload().candidates;
    stubFetch(editBootstrap, editPayload({
      candidates: [
        { ...candidate!, nominated_by: "bob", nominator_kind: "user", nominator_name: "Bob B" },
        { ...candidate!, id: 12, freeipa_username: "carol", nominator_name: "" },
      ],
    }));
    wrapper = await mountPage(editBootstrap);

    const label = (index: number) => (wrapper!.get(`select[name="candidates-${index}-nominated_by"]`).element as HTMLSelectElement).selectedOptions[0]?.textContent;
    expect(label(0)).toBe("Bob B (bob)");
    expect(label(1)).toBe("org:3 (organization)");
  });

  it("searches candidates within the eligible group, and nominators beyond it, organizations included", async () => {
    type Ajax = { data: (params: { term: string }) => Record<string, string>; processResults: (payload: unknown) => { results: unknown[] } };
    const searches = new Map<string, Ajax>();
    const jquery = Object.assign(
      (element: Element) => ({ select2: (options?: { ajax: Ajax }) => options?.ajax && searches.set(element.getAttribute("name")!, options.ajax) }),
      { fn: { select2: () => undefined } },
    );
    vi.stubGlobal("jQuery", jquery);
    stubFetch(editBootstrap, editPayload({ election: { ...editPayload().election, eligible_group_cn: "board" } }));
    wrapper = await mountPage(editBootstrap);

    expect(searches.get("candidates-0-freeipa_username")!.data({ term: "al" })).toEqual({
      q: "al", start_datetime: "2026-06-04T15:42", eligible_group_cn: "board",
    });
    const nominators = searches.get("candidates-0-nominated_by")!;
    expect(nominators.data({ term: "al" })).toEqual({ q: "al", start_datetime: "2026-06-04T15:42" });
    expect(nominators.processResults({
      users: [{ username: "bob", full_name: "Bob B" }],
      organizations: [{ id: "org:3", name: "Acme" }],
    }).results).toEqual([{ id: "bob", text: "Bob B (bob)" }, { id: "org:3", text: "Acme (organization)" }]);
  });

  it("keeps the compose card's Save as dialog out of the election form", async () => {
    const fetchMock = stubFetch(editBootstrap, editPayload(), (url, init) => (url === editBootstrap.templateSaveAsUrl && init?.method === "POST"
      ? { body: { ok: true, id: 9, name: "Reminder" } }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    await wrapper.get('[data-compose-action="save-as"]').trigger("click");
    const dialog = document.body.querySelector<HTMLElement>(".modal")!;
    expect(wrapper.element.contains(dialog)).toBe(false);
    const name = dialog.querySelector<HTMLInputElement>("input")!;
    name.value = "Reminder";
    name.dispatchEvent(new Event("input"));
    dialog.querySelector("form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await flushPromises();

    expect(fetchMock.mock.calls.some(([input]) => String(input) === editBootstrap.saveApiUrl)).toBe(false);
    expect(postedBody(fetchMock, editBootstrap.templateSaveAsUrl).get("name")).toBe("Reminder");
    expect((wrapper.get('select[name="email_template_id"]').element as HTMLSelectElement).value).toBe("9");

    // Save as is an explicit choice to keep the new template with the election.
    document.body.querySelector<HTMLButtonElement>(".modal .btn-primary")!.click();
    await flushPromises();
    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();
    expect(postedBody(fetchMock, editBootstrap.saveApiUrl).get("email_save_mode")).toBe("save");
  });

  it("deletes the draft from a confirmation modal and returns to the elections list", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const fetchMock = stubFetch(editBootstrap, editPayload(), (url, init) => (url === editBootstrap.deleteApiUrl && init?.method === "POST"
      ? { body: { ok: true } }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    await wrapper.findAll("button").find((button) => button.text() === "Delete Draft")!.trigger("click");
    const modal = wrapper.get("#delete-draft-election-modal");
    expect(modal.text()).toContain("Delete this draft election?");
    await modal.findAll("button").find((button) => button.text() === "Delete draft")!.trigger("click");
    await flushPromises();

    expect(fetchMock.mock.calls.some(([input, init]) => String(input) === editBootstrap.deleteApiUrl && init?.method === "POST")).toBe(true);
    expect(assign).toHaveBeenCalledWith("/elections/");
  });

  it("leaves the editor once the election has started", async () => {
    const reload = vi.fn();
    vi.stubGlobal("location", { ...window.location, reload });
    stubFetch(editBootstrap, editPayload(), (url) => {
      if (url === editBootstrap.startPreviewApiUrl) {
        return { body: { ok: true, start_preview: { election_name: "Board", number_of_seats: 1, candidate_count: 1, eligible_voter_count: 3, fillable_seat_count: 1 } } };
      }
      return url === editBootstrap.startApiUrl ? { body: { ok: true, mail_progress: null } } : undefined;
    });
    wrapper = await mountPage(editBootstrap);

    await wrapper.findAll("button").find((button) => button.text() === "Start Election")!.trigger("click");
    await flushPromises();
    await wrapper.get("#start-election-submit").trigger("click");
    await flushPromises();

    // A started election can no longer be edited: its edit route leads to the election's page.
    expect(reload).toHaveBeenCalledOnce();
  });

  describe("starting with the form as it is", () => {
    // The editor's saves, the start's preview and the two starts, in the order they were asked for.
    function startRoutes(overrides: { save?: { status?: number; body: unknown }; preview?: { status?: number; body: unknown } } = {}) {
      const calls: string[] = [];
      let saved = editPayload();
      const route: Route = (url, init) => {
        if (url === editBootstrap.apiUrl) {
          return { body: saved };
        }
        if (url === editBootstrap.saveApiUrl) {
          calls.push("save");
          if (!overrides.save) {
            const name = String((init!.body as FormData).get("name"));
            saved = editPayload({ election: { ...saved.election, name } });
          }
          return overrides.save ?? { body: { ok: true, election: { id: 5 } } };
        }
        if (url === editBootstrap.startPreviewApiUrl) {
          calls.push("preview");
          return overrides.preview ?? {
            body: {
              ok: true,
              start_preview: {
                election_name: saved.election.name,
                start_datetime: saved.election.start_datetime,
                end_datetime: saved.election.end_datetime,
                number_of_seats: 3,
                quorum: 10,
                candidate_count: 1,
                eligible_voter_count: 3,
                fillable_seat_count: 1,
              },
            },
          };
        }
        if (url === editBootstrap.autoStartApiUrl) {
          calls.push("auto-start");
          return { body: { ok: true, election: { auto_start_enabled: true } } };
        }
        return undefined;
      };
      return { calls, route };
    }

    const startButton = () => wrapper!.findAll("button").find((button) => button.text() === "Start Election")!;
    const autoStartButton = () => wrapper!.get('[aria-label="Enable automatic start at the scheduled start time"]');

    async function press(button: { trigger: (event: string) => Promise<void> }): Promise<void> {
      await button.trigger("click");
      await flushPromises();
    }

    async function mountWith(routes: ReturnType<typeof startRoutes>) {
      const fetchMock = stubFetch(editBootstrap, editPayload(), routes.route);
      wrapper = await mountPage(editBootstrap);
      return fetchMock;
    }

    it("saves the changes first, and lists the saved election", async () => {
      const routes = startRoutes();
      const fetchMock = await mountWith(routes);
      await wrapper!.get("#id_name").setValue("Board election, revised");
      await wrapper!.get("#id_quorum").setValue("40");

      await press(startButton());

      expect(routes.calls).toEqual(["save", "preview"]);
      expect(postedBody(fetchMock, editBootstrap.saveApiUrl).get("quorum")).toBe("40");
      const modal = wrapper!.get("#start-election-modal");
      expect(modal.text()).toContain("Your changes were saved.");
      expect(modal.text()).toContain("Board election, revised");

      // Saved, so nothing is left to save.
      await press(modal.get(".modal-footer button.btn-outline-secondary"));
      await press(startButton());
      expect(routes.calls).toEqual(["save", "preview", "preview"]);
      expect(wrapper!.get("#start-election-modal").text()).not.toContain("Your changes were saved.");
    });

    it("saves nothing when nothing was changed, or a change was taken back", async () => {
      const routes = startRoutes();
      await mountWith(routes);
      await wrapper!.get("#id_name").setValue("Other");
      await wrapper!.get("#id_name").setValue("Board election");

      await press(startButton());

      expect(routes.calls).toEqual(["preview"]);
    });

    it.each([
      ["start", startButton],
      ["automatic start", autoStartButton],
    ])("goes no further with the %s when the save is refused", async (_case, button) => {
      const routes = startRoutes({ save: { status: 400, body: { ok: false, errors: { name: ["Too long."] } } } });
      await mountWith(routes);
      await wrapper!.get("#id_name").setValue("Board election, revised");

      await press(button());

      expect(routes.calls).toEqual(["save"]);
      expect(wrapper!.find("#start-election-modal").exists()).toBe(false);
      expect(wrapper!.text()).toContain("Please correct the errors below.");
      expect(wrapper!.text()).toContain("Too long.");
      expect(startButton().attributes("disabled")).toBeUndefined();
    });

    it("does not send a form that fails the browser's checks", async () => {
      const routes = startRoutes();
      await mountWith(routes);
      await wrapper!.get("#id_name").setValue("");

      await press(startButton());

      expect(routes.calls).toEqual([]);
      expect(wrapper!.get("#id_name").classes()).toContain("is-invalid");
    });

    it("saves once however often Start is clicked", async () => {
      const routes = startRoutes();
      await mountWith(routes);
      await wrapper!.get("#id_name").setValue("Board election, revised");

      const button = startButton();
      void button.trigger("click");
      await press(button);

      expect(routes.calls).toEqual(["save", "preview"]);
    });

    it("says the draft was saved when the start can't be prepared after it", async () => {
      const routes = startRoutes({ preview: { status: 500, body: {} } });
      await mountWith(routes);
      await wrapper!.get("#id_name").setValue("Board election, revised");

      await press(startButton());

      expect(wrapper!.text()).toContain("Draft saved.");
      expect(wrapper!.text()).toContain("Unable to prepare the election start.");
      expect(wrapper!.find("#start-election-modal").exists()).toBe(false);
    });

    it("saves the changes before switching on the automatic start", async () => {
      const routes = startRoutes();
      await mountWith(routes);
      await wrapper!.get("#id_name").setValue("Board election, revised");

      await press(autoStartButton());

      expect(routes.calls).toEqual(["save", "auto-start"]);
    });

    it("asks how to save a changed email first, and starts nothing when that is cancelled", async () => {
      const routes = startRoutes();
      const fetchMock = await mountWith(routes);
      await pickOption(wrapper!.get('select[name="email_template_id"]').element as HTMLSelectElement, "2", "other");

      await press(startButton());
      expect(routes.calls).toEqual([]);
      await press(wrapper!.get("#edit-template-changed-modal .btn-outline-secondary"));

      expect(routes.calls).toEqual([]);
      expect(wrapper!.find("#start-election-modal").exists()).toBe(false);
      expect(startButton().attributes("disabled")).toBeUndefined();

      await press(startButton());
      await press(wrapper!.get("#edit-keep-existing-email-btn"));

      expect(routes.calls).toEqual(["save", "preview"]);
      expect(postedBody(fetchMock, editBootstrap.saveApiUrl).get("email_save_mode")).toBe("keep_existing");
    });
  });

  const END_PROBLEM = { end_datetime: ["The end must be after the start."] };

  it("labels the dates as UTC and gives the manager's own time below each", async () => {
    vi.stubEnv("TZ", "Europe/Berlin");
    stubFetch(editBootstrap, editPayload());
    wrapper = await mountPage(editBootstrap);

    expect(wrapper.get("label[for='id_start_datetime']").text()).toContain("Start (UTC)");
    expect(wrapper.get("label[for='id_end_datetime']").text()).toContain("End (UTC)");
    const help = (id: string) => wrapper!.get(`#${id}-help`).text();
    expect(help("id_start_datetime")).toContain("17:42 your time (Europe/Berlin)");
    expect(help("id_start_datetime")).toContain("Eligibility cutoff date: Jun 3, 2026");
    expect(help("id_end_datetime")).toBe("17:42 your time (Europe/Berlin)");

    await wrapper.get("#id_end_datetime").setValue("2026-06-11T23:00");
    expect(help("id_end_datetime")).toBe("Jun 12, 2026, 01:00 your time (Europe/Berlin)");
    vi.unstubAllEnvs();
  });

  const warning = () => wrapper!.find(".alert-warning[data-draft-problem]");

  it("says that a saved draft cannot start yet, with the reason on its field", async () => {
    stubFetch(editBootstrap, editPayload({ problems: END_PROBLEM }));
    wrapper = await mountPage(editBootstrap);

    expect(warning().text()).toBe("Draft saved, but it can't start yet: the end must be after the start.");
    expect(wrapper.get("#id_end_datetime").classes()).toContain("is-invalid");
    expect(wrapper.findAll(".invalid-feedback").map((message) => message.text())).toEqual(["The end must be after the start."]);
    // It is saved: leaving asks nothing.
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(false);
  });

  it.each([
    ["as it was saved", ""],
    ["after saving a change", "Board election, revised"],
  ])("offers no start for a draft with a problem, %s, and points at the problem", async (_case, name) => {
    const fetchMock = stubFetch(editBootstrap, editPayload({ problems: END_PROBLEM }), savingRoute);
    wrapper = await mountPage(editBootstrap);
    if (name) {
      await wrapper.get("#id_name").setValue(name);
    }

    await wrapper.findAll("button").find((button) => button.text() === "Start Election")!.trigger("click");
    await flushPromises();

    expect(wrapper.find("#start-election-modal").exists()).toBe(false);
    expect(fetchMock.mock.calls.some(([input]) => String(input) === editBootstrap.startPreviewApiUrl)).toBe(false);
    expect(document.activeElement).toBe(warning().element);
  });

  it("names the first of several problems and counts the others", async () => {
    stubFetch(editBootstrap, editPayload({ problems: { ...END_PROBLEM, eligible_group_cn: ["Unknown group."] } }));
    wrapper = await mountPage(editBootstrap);

    expect(warning().text()).toBe("Draft saved, but it can't start yet: the end must be after the start. 1 more problem to fix.");
  });

  it("replaces 'Draft saved.' with the problem, until a save that has none", async () => {
    let problems: Record<string, string[]> = END_PROBLEM;
    stubFetch(editBootstrap, editPayload(), (url, init) => {
      if (url === editBootstrap.apiUrl) {
        return { body: editPayload({ problems }) };
      }
      return savingRoute(url, init);
    });
    wrapper = await mountPage(editBootstrap);
    const form = wrapper.get("form#election-edit-form");

    await form.trigger("submit");
    await flushPromises();
    expect(warning().text()).toContain("can't start yet");
    expect(wrapper.find(".alert-success").exists()).toBe(false);

    problems = {};
    await form.trigger("submit");
    await flushPromises();
    expect(warning().exists()).toBe(false);
    expect(wrapper.get(".alert-success").text()).toBe("Draft saved.");
    expect(wrapper.get("#id_end_datetime").classes()).not.toContain("is-invalid");
  });

  it("keeps the last save's warning out of the way of a refused save", async () => {
    stubFetch(editBootstrap, editPayload({ problems: END_PROBLEM }), (url, init) => (url === editBootstrap.saveApiUrl && init?.method === "POST"
      ? { status: 400, body: { ok: false, errors: { name: ["Name taken."] } } }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();

    expect(warning().exists()).toBe(false);
    expect(wrapper.get(".alert-danger").text()).toBe("Please correct the errors below.");
  });

  it("no longer says 'Draft saved.' once the browser refuses the next save", async () => {
    stubFetch(editBootstrap, editPayload(), savingRoute);
    wrapper = await mountPage(editBootstrap);
    const form = wrapper.get("form#election-edit-form");
    await form.trigger("submit");
    await flushPromises();
    expect(wrapper.find(".alert-success").exists()).toBe(true);

    await wrapper.get("#id_name").setValue("");
    await form.trigger("submit");
    await flushPromises();

    expect(wrapper.find(".alert-success").exists()).toBe(false);
  });

  it("keeps an address the save did not take in its field, unsaved, and does not start on it", async () => {
    const fetchMock = stubFetch(editBootstrap, editPayload(), (url, init) => (url === editBootstrap.saveApiUrl && init?.method === "POST"
      ? { body: { ok: true, election: { id: 5 }, problems: { url: ["Enter a valid URL."] } } }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    await wrapper.get("#id_url").setValue("http://nowhere");
    await wrapper.findAll("button").find((button) => button.text() === "Start Election")!.trigger("click");
    await flushPromises();

    expect(warning().text()).toBe("Draft saved, but not the URL: enter a valid URL.");
    expect((wrapper.get("#id_url").element as HTMLInputElement).value).toBe("http://nowhere");
    expect(wrapper.get("#id_url").classes()).toContain("is-invalid");
    expect(document.activeElement).toBe(wrapper.get("#id_url").element);
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(true);
    expect(fetchMock.mock.calls.some(([input]) => String(input) === editBootstrap.startPreviewApiUrl)).toBe(false);
  });

  it("gives each candidate and group a block of labelled fields, and each refusal to its own block", async () => {
    const two = editPayload();
    two.candidates.push({ ...two.candidates[0]!, id: 12, freeipa_username: "bob", full_name: "Bob B", description: "One.\n\nTwo." });
    stubFetch(editBootstrap, two, (url, init) => (url === editBootstrap.saveApiUrl && init?.method === "POST"
      ? { status: 400, body: { ok: false, candidate_errors: [{}, { url: ["Enter a valid URL."] }] } }
      : undefined));
    wrapper = await mountPage(editBootstrap);
    await wrapper.get("form#election-edit-form").trigger("submit");
    await flushPromises();

    const labels = (block: string) => wrapper!.get(block).findAll("label:not(.visually-hidden)")
      .map((label) => label.element.childNodes[0]!.textContent!.trim());
    expect(labels(".candidate-form-row")).toEqual(["Candidate", "Nominated by", "Statement", "Link"]);
    expect(labels(".group-form-row")).toEqual(["Group name", "Max electable", "Group candidates"]);

    const [first, second] = wrapper.findAll(".candidate-form-row");
    expect(second!.text()).toContain("Enter a valid URL.");
    expect(first!.text()).not.toContain("Enter a valid URL.");
    expect((second!.get("textarea").element as HTMLTextAreaElement).value).toBe("One.\n\nTwo.");
    expect(formData(wrapper).get("candidates-1-description")).toContain("\n");
  });

  it("keeps the keyboard's place when a row is removed", async () => {
    stubFetch(editBootstrap, editPayload());
    wrapper = await mountPage(editBootstrap);

    for (const [row, add] of [[".candidate-form-row", "#candidates-add-row"], [".group-form-row", "#groups-add-row"]]) {
      const remove = wrapper.get(`${row} .election-edit-remove-row`);
      (remove.element as HTMLButtonElement).focus();
      await remove.trigger("click");
      expect(document.activeElement).toBe(wrapper.get(add!).element);
    }
  });

  it("names the saved start beside the start button, not the unsaved one, and none for a draft with a problem", async () => {
    const future = { ...editPayload().election, start_datetime: "2999-06-04T15:42:00+00:00" };
    stubFetch(editBootstrap, editPayload({ election: future }));
    wrapper = await mountPage(editBootstrap);
    const note = () => wrapper!.get("[data-election-automation-note]").text().replace(/\s+/g, " ");

    await wrapper.get("#id_start_datetime").setValue("2999-07-01T10:00");
    expect(note()).toContain("The triangle starts it on its own on Jun 4, 2999, 15:42 UTC.");
    wrapper.unmount();

    stubFetch(editBootstrap, editPayload({ election: future, problems: END_PROBLEM }));
    wrapper = await mountPage(editBootstrap);
    expect(note()).not.toContain("triangle");
  });

  it("keeps the delete modal open with the error when deleting fails", async () => {
    stubFetch(editBootstrap, editPayload(), (url) => (url === editBootstrap.deleteApiUrl
      ? { status: 400, body: { ok: false, error: "Only draft elections can be deleted." } }
      : undefined));
    wrapper = await mountPage(editBootstrap);

    await wrapper.findAll("button").find((button) => button.text() === "Delete Draft")!.trigger("click");
    await wrapper.get("#delete-draft-election-modal .btn-danger").trigger("click");
    await flushPromises();

    expect(wrapper.get("#delete-draft-election-modal .alert-danger").text()).toBe("Only draft elections can be deleted.");
  });
});

describe("eligibilityCutoffDate", () => {
  it("counts back from the start's UTC day", () => {
    expect(eligibilityCutoffDate("2026-06-04T15:42", 1)).toBe("2026-06-03");
    expect(eligibilityCutoffDate("2026-06-10T00:15", 1)).toBe("2026-06-09");
    expect(eligibilityCutoffDate("2026-03-01T23:30+02:00", 1)).toBe("2026-02-28");
    expect(eligibilityCutoffDate("", 1)).toBeNull();
  });
});
