import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import GroupFormPage from "../GroupFormPage.vue";
import type { GroupFormBootstrap } from "../types";

const bootstrap: GroupFormBootstrap = {
  apiUrl: "/api/v1/groups/infra/edit",
  detailUrl: "/group/infra/",
  chatDefaults: {
    mattermostServer: "chat.almalinux.org",
    mattermostTeam: "almalinux",
    ircServer: "irc.libera.chat",
    matrixServer: "matrix.org",
  },
};

describe("GroupFormPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("loads and renders initial group values", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          group: {
            cn: "infra",
            description: "Infrastructure",
            fas_url: "https://example.org/group/infra",
            fas_mailing_list: "infra@example.org",
            fas_discussion_url: "https://discussion.example.org/c/infra",
            fas_irc_channels: ["irc://#infra", "irc://#infra-dev"],
          },
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupFormPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Group info");
    expect((wrapper.get('textarea[name="description"]').element as HTMLTextAreaElement).value).toBe("Infrastructure");
    expect(wrapper.findAll<HTMLInputElement>('input[aria-label="Chat channel"]').map((input) => input.element.value)).toEqual([
      "#infra",
      "#infra-dev",
    ]);
  });

  it("submits the edited chat channels in their stored form", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            group: {
              cn: "infra",
              description: "Infrastructure",
              fas_url: "",
              fas_mailing_list: "",
              fas_discussion_url: "",
              fas_irc_channels: ["mattermost://channels/atomicsig"],
            },
          }),
        ),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, group: { cn: "infra" } })));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupFormPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get('input[aria-label="Chat channel"]').setValue("~sig-core");

    await wrapper.get("form").trigger("submit");
    await flushPromises();
    await flushPromises();

    const putCall = fetchMock.mock.calls[1];
    expect(JSON.parse(String((putCall[1] as RequestInit).body))).toMatchObject({
      fas_irc_channels: "mattermost://channels/sig-core",
    });
  });

  it("shows chat field errors after a failed save", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            group: {
              cn: "infra",
              description: "Infrastructure",
              fas_url: "",
              fas_mailing_list: "",
              fas_discussion_url: "",
              fas_irc_channels: ["mattermost://channels/atomicsig"],
            },
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ok: false,
            error: "Unable to save group info right now.",
            errors: {
              fas_irc_channels: ["Enter a valid chat channel."],
            },
          }),
          { status: 400 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupFormPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();
    await flushPromises();

    expect(wrapper.get("[data-chat-channels-error]").text()).toBe("Enter a valid chat channel.");
    // The rows the operator is fixing stay in place.
    expect(wrapper.get<HTMLInputElement>('input[aria-label="Chat channel"]').element.value).toBe("~atomicsig");
  });

  it("submits updates and redirects on success", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            group: {
              cn: "infra",
              description: "Infrastructure",
              fas_url: "https://example.org/infra",
              fas_mailing_list: "infra@example.org",
              fas_discussion_url: "https://discussion.example.org/c/infra",
              fas_irc_channels: ["irc://#infra", "irc://#infra-dev"],
            },
          }),
        ),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, group: { cn: "infra" } })));
    vi.stubGlobal("fetch", fetchMock);
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });

    const wrapper = mount(GroupFormPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get('textarea[name="description"]').setValue("Updated");
    await wrapper.get('form').trigger("submit");
    await flushPromises();
    await flushPromises();

    const putCall = fetchMock.mock.calls[1];
    expect(String(putCall[0])).toContain("/api/v1/groups/infra/edit");
    expect((putCall[1] as RequestInit).method).toBe("PUT");
    expect(JSON.parse(String((putCall[1] as RequestInit).body))).toEqual({
      description: "Updated",
      fas_url: "https://example.org/infra",
      fas_mailing_list: "infra@example.org",
      fas_discussion_url: "https://discussion.example.org/c/infra",
      fas_irc_channels: "irc://#infra\nirc://#infra-dev",
    });
    expect(assign).toHaveBeenCalledExactlyOnceWith("/group/infra/");
  });

  it("says the save failed beside the field errors, and drops both once a retry goes through", async () => {
    const group = { cn: "infra", description: "", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [] };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ group })))
      // form_errors_response sends field errors only.
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: false, errors: { fas_url: ["Enter a valid URL."] } }), { status: 400 }))
      .mockReturnValueOnce(new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(GroupFormPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("Unable to save group info right now.");
    expect(wrapper.text()).toContain("Enter a valid URL.");
    expect(wrapper.get('input[name="fas_url"]').classes()).toContain("is-invalid");

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).not.toContain("Unable to save group info right now.");
    expect(wrapper.text()).not.toContain("Enter a valid URL.");
    expect(wrapper.get("button[type=submit]").attributes("disabled")).toBeDefined();
  });

  it("shows that the editor could not be loaded instead of an empty form", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Only sponsors can edit group info." }), { status: 403 })));
    const wrapper = mount(GroupFormPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("Unable to load group editor right now.");
    expect(wrapper.find("form").exists()).toBe(false);
  });

  it("labels each control and does not post while a URL is malformed", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          group: { cn: "infra", description: "", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [] },
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(GroupFormPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    await flushPromises();

    for (const label of ["Description", "URL", "Mailing list", "Discussion URL"]) {
      const control = wrapper.findAll("label").find((candidate) => candidate.text() === label);
      expect(document.getElementById(control?.attributes("for") ?? "")).not.toBeNull();
    }

    await wrapper.get('input[name="fas_url"]').setValue("not a url");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(wrapper.get('input[name="fas_url"]').classes()).toContain("is-invalid");
    expect(wrapper.get('input[name="fas_discussion_url"]').classes()).not.toContain("is-invalid");
    wrapper.unmount();
  });

  it("goes to the refused field, and puts what belongs to none in the alert", async () => {
    const group = { cn: "infra", description: "", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [] };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ group })))
      .mockResolvedValueOnce(new Response(
        JSON.stringify({ ok: false, errors: { fas_url: ["Enter a valid URL."], __all__: ["FreeIPA is read-only."] } }),
        { status: 400 },
      ));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(GroupFormPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(document.activeElement?.getAttribute("name")).toBe("fas_url");
    expect(wrapper.get('[role="status"]').text()).toBe("Not saved yet: URL: Enter a valid URL.");
    expect(wrapper.get(".alert-danger").text()).toContain("FreeIPA is read-only.");
    wrapper.unmount();
  });

  it("says why a mailing list that is not an address is refused, before posting", async () => {
    const group = { cn: "infra", description: "", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [] };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ group })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(GroupFormPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();

    await wrapper.get('input[name="fas_mailing_list"]').setValue("nope");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain("Enter an email address, for example wiki@lists.almalinux.org");
    wrapper.unmount();
  });
});
