<script setup lang="ts">
import { computed } from "vue";

import FormField from "../shared/components/FormField.vue";
import ListEditor from "../shared/components/ListEditor.vue";
import type { ListOptions } from "../shared/listValue";
import { fieldAttrs } from "../shared/serverForm";
import ChatHelp from "./ChatHelp.vue";
import { fieldsByName, hasFieldErrors, invalidFieldClass } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import SectionNotices from "./SectionNotices.vue";
import SettingsCard from "./SettingsCard.vue";
import type { SettingsPayload } from "./types";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { useSettingsPage } from "./useSettingsPage";

const props = defineProps<{ payload: SettingsPayload }>();

const page = useSettingsPage();
const { bootstrap, submitting } = page;

const chatDefaults = props.payload.socials.chatDefaults;
const lists: Record<string, ListOptions> = {
  fasWebsiteUrl: { splitComma: true },
  fasRssUrl: { splitComma: true },
  fasIRCNick: { chat: { kind: "nickname", defaults: chatDefaults } },
};
const socials = page.section("socials", (data) => ({ socials: data.form }), lists);

const fieldLabels: Record<string, string> = {
  fasWebsiteUrl: "Website or blog",
  fasRssUrl: "RSS feed",
  fasIRCNick: "Chat nicknames",
  fasGitHubUsername: "GitHub username",
  fasGitLabUsername: "GitLab username",
};

const socialsFields = computed(() => fieldsByName(socials.data.form));
</script>

<template>
  <div class="tab-pane" :class="{ active: page.activeTab.value === 'socials' }" data-settings-tab-pane="socials">
    <form novalidate class="m-0" @submit.prevent="page.saveTab(socials, $event, bootstrap.routeConfig.socialsSubmitUrl, socials.data.form, fieldLabels, 'Socials saved.')">
      <SettingsCard title="Chat">
        <SectionNotices :notices="socials.notices" />
        <FormAlerts :form="socials.data.form" :labels="fieldLabels" />

        <FormField v-if="socialsFields.fasIRCNick" input-id="id_fasIRCNick" :field="socialsFields.fasIRCNick" :label="fieldLabels.fasIRCNick">
          <ListEditor v-model="socialsFields.fasIRCNick.value" v-bind="lists.fasIRCNick" :invalid="hasFieldErrors(socialsFields.fasIRCNick)" name="fasIRCNick" input-id="id_fasIRCNick" :label="fieldLabels.fasIRCNick" add-label="Add nickname" add-title="Add another chat nickname">
            <template #help="{ schemes }"><ChatHelp :schemes="schemes" :defaults="chatDefaults" /></template>
          </ListEditor>
        </FormField>
      </SettingsCard>

      <SettingsCard title="Websites and code">
        <div class="row">
          <FormField v-if="socialsFields.fasGitHubUsername" class="col-md-6" :field="socialsFields.fasGitHubUsername" :label="fieldLabels.fasGitHubUsername">
            <div class="input-group">
              <span class="input-group-text">@</span>
              <input :id="socialsFields.fasGitHubUsername.id" v-model="socialsFields.fasGitHubUsername.value" name="fasGitHubUsername" type="text" :class="invalidFieldClass(socialsFields.fasGitHubUsername)" v-bind="fieldAttrs(socialsFields.fasGitHubUsername)">
            </div>
          </FormField>
          <FormField v-if="socialsFields.fasGitLabUsername" class="col-md-6" :field="socialsFields.fasGitLabUsername" :label="fieldLabels.fasGitLabUsername">
            <div class="input-group">
              <span class="input-group-text">@</span>
              <input :id="socialsFields.fasGitLabUsername.id" v-model="socialsFields.fasGitLabUsername.value" name="fasGitLabUsername" type="text" :class="invalidFieldClass(socialsFields.fasGitLabUsername)" v-bind="fieldAttrs(socialsFields.fasGitLabUsername)">
            </div>
          </FormField>
        </div>

        <FormField v-if="socialsFields.fasWebsiteUrl" input-id="id_fasWebsiteUrl" :field="socialsFields.fasWebsiteUrl" :label="fieldLabels.fasWebsiteUrl">
          <ListEditor v-model="socialsFields.fasWebsiteUrl.value" v-bind="lists.fasWebsiteUrl" :invalid="hasFieldErrors(socialsFields.fasWebsiteUrl)" name="fasWebsiteUrl" input-id="id_fasWebsiteUrl" :label="fieldLabels.fasWebsiteUrl" add-label="Add website" add-title="Add another website" input-type="url" placeholder="https://example.com" />
        </FormField>

        <FormField v-if="socialsFields.fasRssUrl" input-id="id_fasRssUrl" :field="socialsFields.fasRssUrl" :label="fieldLabels.fasRssUrl">
          <ListEditor v-model="socialsFields.fasRssUrl.value" v-bind="lists.fasRssUrl" :invalid="hasFieldErrors(socialsFields.fasRssUrl)" name="fasRssUrl" input-id="id_fasRssUrl" :label="fieldLabels.fasRssUrl" add-label="Add RSS feed" add-title="Add another RSS feed" input-type="url" placeholder="https://example.com/rss.xml" />
        </FormField>

        <template #footer>
          <button type="submit" class="btn btn-primary" title="Save social accounts" :disabled="submitting">Save socials</button>
        </template>
      </SettingsCard>
    </form>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(socials)" />
  </div>
</template>
