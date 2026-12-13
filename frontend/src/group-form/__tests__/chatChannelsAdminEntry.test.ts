import { afterEach, describe, expect, it } from "vitest";

import { mountAdminChatChannelEditors } from "../../entrypoints/chatChannelsAdmin";

describe("mountAdminChatChannelEditors", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("replaces the admin form's chat channels textarea with the list editor, once", () => {
    document.body.innerHTML = `
      <script id="admin-chat-networks" type="application/json">{"mattermost": {"default_server": "chat.example.org", "default_team": "example"}, "irc": {"default_server": "irc.libera.chat"}, "matrix": {"default_server": "matrix.org"}}</script>
      <form>
        <label for="id_fas_irc_channels">Fas irc channels</label>
        <textarea id="id_fas_irc_channels" name="fas_irc_channels" data-chat-channels-editor="1">mattermost:/channels/legacy
mattermost://chat.almalinux.org/almalinux/channels/other</textarea>
      </form>
    `;

    mountAdminChatChannelEditors();
    mountAdminChatChannelEditors();

    const inputs = Array.from(document.querySelectorAll<HTMLInputElement>('input[aria-label="Chat channel"]'));
    expect(inputs.map((input) => input.value)).toEqual(["~legacy", "~other:chat.almalinux.org:almalinux"]);
    expect(inputs[0].id).toBe("id_fas_irc_channels");
    const submitted = document.querySelectorAll<HTMLTextAreaElement>('textarea[name="fas_irc_channels"]');
    expect(submitted).toHaveLength(1);
    expect(submitted[0].value).toBe("mattermost://channels/legacy\nmattermost://chat.almalinux.org/almalinux/channels/other");
  });
});
