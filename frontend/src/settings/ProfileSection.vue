<script setup lang="ts">
import { computed, nextTick, onMounted } from "vue";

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
const { bootstrap, submitting, identity } = page;

const chatDefaults = props.payload.profile.chatDefaults;
const lists: Record<string, ListOptions> = {
  fasWebsiteUrl: { splitComma: true },
  fasRssUrl: { splitComma: true },
  fasIRCNick: { chat: { kind: "nickname", defaults: chatDefaults } },
};
const profile = page.section("profile", (data) => ({ profile: data.form }), lists);

const fieldLabels: Record<string, string> = {
  givenname: "First name",
  sn: "Last name",
  country_code: "Country",
  fasPronoun: "Pronouns",
  fasLocale: "Locale",
  fasTimezone: "Timezone",
  fasWebsiteUrl: "Website or blog",
  fasRssUrl: "RSS feed",
  fasIRCNick: "Chat nicknames",
  fasGitHubUsername: "GitHub username",
  fasGitLabUsername: "GitLab username",
};

const profileFields = computed(() => fieldsByName(profile.data.form));

onMounted(() => {
  nextTick(() => {
    if (profile.data.highlight === "country_code") {
      document.getElementById("id_country_code")?.focus();
    }
  });
});
</script>

<template>
  <div class="tab-pane" :class="{ active: page.activeTab.value === 'profile' }" data-settings-tab-pane="profile">
    <form novalidate class="m-0" @submit.prevent="page.saveTab(profile, $event, bootstrap.routeConfig.profileSubmitUrl, profile.data.form, fieldLabels, 'Profile saved.', { followReturn: true })">
      <SettingsCard title="Personal details">
        <SectionNotices :notices="profile.notices" />
        <FormAlerts :form="profile.data.form" :labels="fieldLabels" />

        <!-- Below lg the list beside the content, which holds the avatar, is a menu. -->
        <div class="d-flex d-lg-none align-items-center mb-3">
          <img :src="identity.avatarUrl" class="rounded-circle me-3" style="width:64px;height:64px;object-fit:cover;" alt="Avatar">
          <button type="button" class="btn btn-sm btn-outline-secondary" title="Update your avatar" @click="page.openAvatarDialog">Change avatar</button>
        </div>

        <div class="row">
          <FormField v-if="profileFields.givenname" class="col-md-6" :field="profileFields.givenname" :label="fieldLabels.givenname">
            <input :id="profileFields.givenname.id" v-model="profileFields.givenname.value" name="givenname" type="text" :class="invalidFieldClass(profileFields.givenname)" v-bind="fieldAttrs(profileFields.givenname)">
          </FormField>
          <FormField v-if="profileFields.sn" class="col-md-6" :field="profileFields.sn" :label="fieldLabels.sn">
            <input :id="profileFields.sn.id" v-model="profileFields.sn.value" name="sn" type="text" :class="invalidFieldClass(profileFields.sn)" v-bind="fieldAttrs(profileFields.sn)">
          </FormField>
          <FormField v-if="profileFields.fasPronoun" class="col-md-6" :field="profileFields.fasPronoun" :label="fieldLabels.fasPronoun" help-text="Separate several with commas.">
            <input :id="profileFields.fasPronoun.id" v-model="profileFields.fasPronoun.value" name="fasPronoun" type="text" :class="invalidFieldClass(profileFields.fasPronoun)" v-bind="fieldAttrs(profileFields.fasPronoun)">
          </FormField>
          <FormField
            v-if="profileFields.country_code"
            id="country-code-field-wrapper"
            class="col-md-6"
            :field="profileFields.country_code"
            :label="fieldLabels.country_code"
            help-text="Required for compliance checks."
          >
            <select :id="profileFields.country_code.id" v-model="profileFields.country_code.value" name="country_code" :class="[invalidFieldClass(profileFields.country_code, 'form-select'), { 'settings-field-highlight': profile.data.highlight === 'country_code' }]" v-bind="fieldAttrs(profileFields.country_code)">
              <option v-for="option in profileFields.country_code.options || []" :key="option.value || '__empty__'" :value="option.value">{{ option.label }}</option>
            </select>
          </FormField>
        </div>
        <datalist id="pronoun-options">
          <option value="she / her / hers"></option>
          <option value="he / him / his"></option>
          <option value="they / them / theirs"></option>
        </datalist>
      </SettingsCard>

      <SettingsCard title="Language and time">
        <div class="row">
          <template v-for="name in ['fasLocale', 'fasTimezone']" :key="name">
            <FormField v-if="profileFields[name]" class="col-md-6" :field="profileFields[name]" :label="fieldLabels[name]">
              <select :id="profileFields[name].id" v-model="profileFields[name].value" :name="name" :class="invalidFieldClass(profileFields[name], 'form-select')" v-bind="fieldAttrs(profileFields[name])">
                <option v-for="option in profileFields[name].options || []" :key="option.value || '__empty__'" :value="option.value">{{ option.label }}</option>
              </select>
            </FormField>
          </template>
        </div>
      </SettingsCard>

      <SettingsCard title="Chat">
        <FormField v-if="profileFields.fasIRCNick" input-id="id_fasIRCNick" :field="profileFields.fasIRCNick" :label="fieldLabels.fasIRCNick">
          <ListEditor v-model="profileFields.fasIRCNick.value" v-bind="lists.fasIRCNick" :invalid="hasFieldErrors(profileFields.fasIRCNick)" name="fasIRCNick" input-id="id_fasIRCNick" :label="fieldLabels.fasIRCNick" add-label="Add nickname" add-title="Add another chat nickname">
            <template #help="{ schemes }"><ChatHelp :schemes="schemes" :defaults="chatDefaults" /></template>
          </ListEditor>
        </FormField>
      </SettingsCard>

      <SettingsCard title="Websites and code">
        <div class="row">
          <FormField v-if="profileFields.fasGitHubUsername" class="col-md-6" :field="profileFields.fasGitHubUsername" :label="fieldLabels.fasGitHubUsername">
            <div class="input-group">
              <span class="input-group-text">@</span>
              <input :id="profileFields.fasGitHubUsername.id" v-model="profileFields.fasGitHubUsername.value" name="fasGitHubUsername" type="text" :class="invalidFieldClass(profileFields.fasGitHubUsername)" v-bind="fieldAttrs(profileFields.fasGitHubUsername)">
            </div>
          </FormField>
          <FormField v-if="profileFields.fasGitLabUsername" class="col-md-6" :field="profileFields.fasGitLabUsername" :label="fieldLabels.fasGitLabUsername">
            <div class="input-group">
              <span class="input-group-text">@</span>
              <input :id="profileFields.fasGitLabUsername.id" v-model="profileFields.fasGitLabUsername.value" name="fasGitLabUsername" type="text" :class="invalidFieldClass(profileFields.fasGitLabUsername)" v-bind="fieldAttrs(profileFields.fasGitLabUsername)">
            </div>
          </FormField>
        </div>

        <FormField v-if="profileFields.fasWebsiteUrl" input-id="id_fasWebsiteUrl" :field="profileFields.fasWebsiteUrl" :label="fieldLabels.fasWebsiteUrl">
          <ListEditor v-model="profileFields.fasWebsiteUrl.value" v-bind="lists.fasWebsiteUrl" :invalid="hasFieldErrors(profileFields.fasWebsiteUrl)" name="fasWebsiteUrl" input-id="id_fasWebsiteUrl" :label="fieldLabels.fasWebsiteUrl" add-label="Add website" add-title="Add another website" input-type="url" placeholder="https://example.com" />
        </FormField>

        <FormField v-if="profileFields.fasRssUrl" input-id="id_fasRssUrl" :field="profileFields.fasRssUrl" :label="fieldLabels.fasRssUrl">
          <ListEditor v-model="profileFields.fasRssUrl.value" v-bind="lists.fasRssUrl" :invalid="hasFieldErrors(profileFields.fasRssUrl)" name="fasRssUrl" input-id="id_fasRssUrl" :label="fieldLabels.fasRssUrl" add-label="Add RSS feed" add-title="Add another RSS feed" input-type="url" placeholder="https://example.com/rss.xml" />
        </FormField>

        <template #footer>
          <button type="submit" class="btn btn-primary" title="Save profile changes" :disabled="submitting">Save profile</button>
        </template>
      </SettingsCard>
    </form>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(profile)" />
  </div>
</template>
