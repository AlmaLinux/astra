import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { nextTick } from "vue";

import ListEditor from "../components/ListEditor.vue";

const chatDefaults = {
  mattermostServer: "chat.almalinux.org",
  mattermostTeam: "almalinux",
  ircServer: "irc.libera.chat",
  matrixServer: "matrix.org",
};

function rowValues(wrapper: ReturnType<typeof mount>): string[] {
  return wrapper.findAll<HTMLInputElement>("tbody input").map((input) => input.element.value);
}

function lastEmitted(wrapper: ReturnType<typeof mount>): string | undefined {
  return (wrapper.emitted("update:modelValue") ?? []).at(-1)?.[0] as string | undefined;
}

describe("ListEditor", () => {
  it("shows stored chat channels in their short form and stores them normalized", async () => {
    const wrapper = mount(ListEditor, {
      props: {
        modelValue: "mattermost://channels/atomicsig\nmattermost:/channels/legacy",
        name: "fas_irc_channels",
        label: "Chat channels",
        addLabel: "Add channel",
        chat: { kind: "channel", defaults: chatDefaults },
      },
    });

    expect(rowValues(wrapper)).toEqual(["~atomicsig", "~legacy"]);
    expect(wrapper.findAll<HTMLSelectElement>("tbody select").map((select) => select.element.value)).toEqual(["mattermost", "mattermost"]);
    expect(lastEmitted(wrapper)).toBe("mattermost://channels/atomicsig\nmattermost://channels/legacy");

    await wrapper.findAll("tbody input")[1].setValue("#infra");
    await wrapper.findAll("tbody select")[1].setValue("irc");

    expect(lastEmitted(wrapper)).toBe("mattermost://channels/atomicsig\nirc://#infra");
    // Server-rendered forms submit the field from the hidden textarea.
    expect(wrapper.get<HTMLTextAreaElement>('textarea[name="fas_irc_channels"]').element.value).toBe(
      "mattermost://channels/atomicsig\nirc://#infra",
    );
  });

  it("adds and removes rows", async () => {
    const wrapper = mount(ListEditor, {
      props: { modelValue: "", label: "Chat Nicknames", addLabel: "Add nickname", chat: { kind: "nickname", defaults: chatDefaults } },
      attachTo: document.body,
    });

    // An empty list still offers one row to type into.
    expect(rowValues(wrapper)).toEqual([""]);
    expect(wrapper.get("tbody input").attributes("placeholder")).toBe("@username");

    await wrapper.get("tbody input").setValue("@alice");
    await wrapper.get("button.btn-outline-secondary:not([aria-label])").trigger("click");
    await nextTick();
    expect(document.activeElement).toBe(wrapper.findAll("tbody input")[1].element);
    await wrapper.findAll("tbody input")[1].setValue("bob");
    await wrapper.findAll("tbody select")[1].setValue("irc");
    expect(lastEmitted(wrapper)).toBe("mattermost://alice\nirc://bob");

    await wrapper.findAll('button[aria-label^="Remove"]')[0].trigger("click");
    expect(rowValues(wrapper)).toEqual(["bob"]);
    expect(lastEmitted(wrapper)).toBe("irc://bob");
    wrapper.unmount();
  });

  it("names each remove button after its entry", async () => {
    const wrapper = mount(ListEditor, {
      props: { modelValue: "https://a.example\nhttps://b.example", label: "Website", addLabel: "Add website" },
    });
    const names = () => wrapper.findAll("tbody button").map((button) => button.attributes("aria-label"));

    expect(names()).toEqual(["Remove https://a.example", "Remove https://b.example"]);
    await wrapper.findAll("tbody input")[1].setValue("  ");
    expect(names()).toEqual(["Remove https://a.example", "Remove empty row"]);
  });

  it("splits plain lists on newlines and, when asked, commas", async () => {
    const wrapper = mount(ListEditor, {
      props: {
        modelValue: "https://a.example, https://b.example\r\n\nhttps://c.example",
        label: "Website or Blog URL",
        addLabel: "Add website URL",
        inputType: "url",
        splitComma: true,
      },
    });

    expect(rowValues(wrapper)).toEqual(["https://a.example", "https://b.example", "https://c.example"]);
    expect(wrapper.find("tbody select").exists()).toBe(false);
    expect(lastEmitted(wrapper)).toBe("https://a.example\nhttps://b.example\nhttps://c.example");
  });

  it("edits multi-line entries in textareas", async () => {
    const wrapper = mount(ListEditor, {
      props: { modelValue: "ssh-ed25519 AAAA one\nssh-rsa BBBB two", name: "ipasshpubkey", label: "SSH Public Keys", addLabel: "Add SSH key", inputType: "textarea" },
    });

    const rows = wrapper.findAll<HTMLTextAreaElement>("tbody textarea");
    expect(rows.map((row) => row.element.value)).toEqual(["ssh-ed25519 AAAA one", "ssh-rsa BBBB two"]);
    expect(rows[0].attributes("aria-label")).toBe("SSH Public Keys");
  });

  it("reloads its rows when the value changes from outside, but not while echoing its own edits", async () => {
    // Like a parent's v-model; the first update arrives while mounting, before `wrapper` exists.
    let parent: ReturnType<typeof mount> | null = null;
    const wrapper = mount(ListEditor, {
      props: {
        modelValue: "a",
        "onUpdate:modelValue": (value: string) => parent?.setProps({ modelValue: value }),
        label: "GPG Key IDs",
        addLabel: "Add GPG key ID",
      },
    });
    parent = wrapper;

    const input = wrapper.get<HTMLInputElement>("tbody input");
    await input.setValue("ab");
    expect(wrapper.get<HTMLInputElement>("tbody input").element).toBe(input.element);

    await wrapper.setProps({ modelValue: "x\ny" });
    expect(rowValues(wrapper)).toEqual(["x", "y"]);
  });
});
