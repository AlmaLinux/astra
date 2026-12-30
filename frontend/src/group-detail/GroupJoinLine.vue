<script setup lang="ts">
// One sentence for somebody outside the group: whom to write to and where to say hello. There is
// no request to join; Team Leads add members.
import { computed } from "vue";

import { buildChatLink, type ChatLink, type ChatLinkConfig } from "../shared/chatLinks";
import { safeExternalHref } from "../shared/externalLinks";
import { userProfileUrl } from "../shared/urlTemplates";

// A piece of the sentence, linked when it has an href.
interface Segment {
  text: string;
  href?: string;
  external?: boolean;
}

const props = defineProps<{
  leadUsernames: string[];
  chatChannels: string[];
  mailingList: string;
  discussionUrl: string;
  chatConfig: ChatLinkConfig;
}>();

// The server a channel is on, when its shortened name doesn't already say.
function chatServer(link: ChatLink): string {
  if (link.display.includes(":")) {
    return "";
  }
  const { irc, matrix, mattermost } = props.chatConfig;
  if (link.display.startsWith("~")) {
    return mattermost.defaultServer;
  }
  return link.href.startsWith("ircs:") ? irc.defaultServer : matrix.defaultServer;
}

const ways = computed<Segment[][]>(() => {
  const found: Segment[][] = [];
  if (props.leadUsernames.length) {
    const names = props.leadUsernames.flatMap((username, index) => [
      ...(index ? [{ text: index === props.leadUsernames.length - 1 ? " or " : ", " }] : []),
      { text: username, href: userProfileUrl(username) },
    ]);
    found.push([{ text: "write to " }, ...names]);
  }
  const chat = props.chatChannels
    .map((channel) => buildChatLink(channel, { kind: "channel", config: props.chatConfig }))
    .find((link) => link !== null);
  if (chat) {
    const server = chatServer(chat);
    found.push([
      { text: "say hello in " },
      { text: chat.display, href: chat.href, external: chat.external },
      ...(server ? [{ text: ` on ${server}` }] : []),
    ]);
  }
  if (props.mailingList) {
    found.push([{ text: "email " }, { text: "the mailing list", href: `mailto:${props.mailingList}` }]);
  }
  const discussion = safeExternalHref(props.discussionUrl);
  if (discussion !== null) {
    found.push([{ text: "ask on " }, { text: "the discussion page", href: discussion, external: true }]);
  }
  return found;
});

const sentence = computed<Segment[]>(() => {
  const joined = ways.value.flatMap((way, index) => [
    ...(index ? [{ text: index === ways.value.length - 1 ? ", or " : ", " }] : []),
    ...way,
  ]);
  if (!joined.length) {
    return [];
  }
  const [first, ...rest] = joined;
  return [
    { text: props.leadUsernames.length ? " Team Leads add new members. " : " " },
    { ...first, text: first.text.charAt(0).toUpperCase() + first.text.slice(1) },
    ...rest,
    { text: "." },
  ];
});
</script>

<template>
  <div v-if="sentence.length" class="alert alert-info" data-group-join>
    <strong>Want to join?</strong><template v-for="(segment, index) in sentence" :key="index"><a v-if="segment.href" class="alert-link" :href="segment.href" :target="segment.external ? '_blank' : undefined" rel="noopener noreferrer">{{ segment.text }}</a><template v-else>{{ segment.text }}</template></template>
  </div>
</template>
