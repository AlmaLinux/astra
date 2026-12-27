<script setup lang="ts">
// How to type a nickname for each chat service the person has picked.
import { computed } from "vue";

import type { ChatDefaults, ChatScheme } from "../shared/chatListCodec";

const props = defineProps<{ schemes: ChatScheme[]; defaults: ChatDefaults }>();

const names: Record<ChatScheme, string> = { mattermost: "Mattermost", irc: "IRC", matrix: "Matrix" };

const rules = computed<Record<ChatScheme, string>>(() => ({
  mattermost: `Uses ${props.defaults.mattermostServer}, team ${props.defaults.mattermostTeam}. On another server, type @name:server:team.`,
  irc: `Uses ${props.defaults.ircServer}. On another server, type name:server.`,
  matrix: `Uses ${props.defaults.matrixServer}. On another server, type @name:server.`,
}));
</script>

<template>
  <div v-if="schemes.length" class="form-text text-muted small mb-2" data-chat-help>
    <div v-for="scheme in schemes" :key="scheme">{{ schemes.length > 1 ? `${names[scheme]}: ` : "" }}{{ rules[scheme] }}</div>
  </div>
</template>
