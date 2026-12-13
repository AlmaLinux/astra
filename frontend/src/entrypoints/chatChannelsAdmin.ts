import "vite/modulepreload-polyfill";

import { createApp } from "vue";

import ListEditor from "../shared/components/ListEditor.vue";
import { readJsonScript } from "../shared/jsonScript";
import { onDomReady } from "../shared/mountPage";

// settings.CHAT_NETWORKS, embedded by the Django admin group form.
interface ChatNetworks {
  mattermost: { default_server: string; default_team: string };
  irc: { default_server: string };
  matrix: { default_server: string };
}

/** Swaps the admin group form's chat channels textarea for the list editor, which submits under the same name. */
export function mountAdminChatChannelEditors(): void {
  const networks = readJsonScript<ChatNetworks>(document, "#admin-chat-networks");
  if (networks === null) {
    return;
  }
  const defaults = {
    mattermostServer: networks.mattermost.default_server,
    mattermostTeam: networks.mattermost.default_team,
    ircServer: networks.irc.default_server,
    matrixServer: networks.matrix.default_server,
  };
  for (const textarea of document.querySelectorAll<HTMLTextAreaElement>('textarea[data-chat-channels-editor="1"]')) {
    const mountPoint = document.createElement("div");
    textarea.replaceWith(mountPoint);
    createApp(ListEditor, {
      modelValue: textarea.value,
      name: textarea.name,
      inputId: textarea.id,
      label: "Chat channel",
      addLabel: "Add channel",
      addTitle: "Add another chat channel",
      chat: { kind: "channel", defaults },
    }).mount(mountPoint);
  }
}

onDomReady(mountAdminChatChannelEditors);
