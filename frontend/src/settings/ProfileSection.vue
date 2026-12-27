<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import ListEditor from "../shared/components/ListEditor.vue";
import VueModal from "../shared/components/VueModal.vue";
import type { ListOptions } from "../shared/listValue";
import { fieldAttrs } from "../shared/serverForm";
import { avatarProviderInfo } from "./avatarProviders";
import { fieldsByName, hasFieldErrors, invalidFieldClass } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import SectionNotices from "./SectionNotices.vue";
import type { SettingsPayload } from "./types";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import type { Notice } from "./useSettingsSection";
import { useSettingsPage } from "./useSettingsPage";

const props = defineProps<{ payload: SettingsPayload }>();

const page = useSettingsPage();
const { bootstrap, submitting } = page;

const chatDefaults = props.payload.profile.chatDefaults;
const lists: Record<string, ListOptions> = {
  fasWebsiteUrl: { splitComma: true },
  fasRssUrl: { splitComma: true },
  fasIRCNick: { chat: { kind: "nickname", defaults: chatDefaults } },
};
const profile = page.section("profile", (data) => ({ profile: data.form }), lists);

const fieldLabels: Record<string, string> = {
  givenname: "First Name",
  sn: "Last Name",
  country_code: "Country",
  fasPronoun: "Pronouns",
  fasLocale: "Locale",
  fasTimezone: "Timezone",
  fasWebsiteUrl: "Website or Blog URL",
  fasRssUrl: "RSS URL",
  fasIRCNick: "Chat Nicknames",
  fasGitHubUsername: "GitHub Username",
  fasGitLabUsername: "GitLab Username",
};

const profileFields = computed(() => fieldsByName(profile.data.form));
const avatarProvider = computed(() => avatarProviderInfo(profile.data.avatarProvider));

const avatarModalOpen = ref(false);
// The avatar dialog shows only its own messages.
const avatarDialog = reactive<{ notices: Notice[] }>({ notices: [] });
page.onClear(() => {
  avatarDialog.notices = [];
});

function openAvatarModal(): void {
  page.clearNotices();
  avatarModalOpen.value = true;
}

// Without a form to send (deleting), the body is empty.
async function changeAvatar(url: string, successText: string, source: Event | FormData = new FormData()): Promise<void> {
  if ((await page.submitSettings(url, source, null, avatarDialog)) === null) {
    return;
  }
  avatarModalOpen.value = false;
  await page.reloadWith(profile, [{ level: "success", text: successText }]);
}

onMounted(() => {
  nextTick(() => {
    if (profile.data.highlight === "country_code") {
      document.getElementById("id_country_code")?.focus();
    }
  });
});
</script>

<template>
  <div class="tab-pane" :class="{ active: page.activeTab.value === 'profile' }" data-settings-tab-pane="profile" role="tabpanel">
    <SectionNotices :notices="profile.notices" />
    <form novalidate class="m-0" @submit.prevent="page.saveTab(profile, $event, bootstrap.routeConfig.profileSubmitUrl, profile.data.form, fieldLabels, 'Profile saved.', { followReturn: true })">
      <FormAlerts :form="profile.data.form" :labels="fieldLabels" />

      <div class="settings-form">
        <div class="settings-profile-hero mb-4">
          <div class="d-flex align-items-center">
            <div class="settings-profile-avatar">
              <img :src="profile.data.avatarUrl" class="img-fluid rounded-circle" style="width:96px;height:96px;object-fit:cover;" alt="Avatar">
            </div>
            <div class="ms-3">
              <button type="button" class="btn btn-outline-secondary" title="Update your avatar" @click="openAvatarModal">Change avatar</button>
              <div class="mt-1"><small class="text-muted">Upload a local avatar, or keep using your current avatar provider.</small></div>
            </div>
          </div>
        </div>

        <div class="row gx-2">
          <FormField v-if="profileFields.givenname" class="col-md-6" :field="profileFields.givenname" :label="fieldLabels.givenname">
            <input :id="profileFields.givenname.id" v-model="profileFields.givenname.value" name="givenname" type="text" :class="invalidFieldClass(profileFields.givenname)" v-bind="fieldAttrs(profileFields.givenname)">
          </FormField>
          <FormField v-if="profileFields.sn" class="col-md-6" :field="profileFields.sn" :label="fieldLabels.sn">
            <input :id="profileFields.sn.id" v-model="profileFields.sn.value" name="sn" type="text" :class="invalidFieldClass(profileFields.sn)" v-bind="fieldAttrs(profileFields.sn)">
          </FormField>
        </div>

        <FormField v-if="profileFields.fasPronoun" :field="profileFields.fasPronoun" :label="fieldLabels.fasPronoun" help-text="Comma-separated.">
          <input :id="profileFields.fasPronoun.id" v-model="profileFields.fasPronoun.value" name="fasPronoun" type="text" :class="invalidFieldClass(profileFields.fasPronoun)" v-bind="fieldAttrs(profileFields.fasPronoun)">
        </FormField>

        <datalist id="pronoun-options">
          <option value="she / her / hers"></option>
          <option value="he / him / his"></option>
          <option value="they / them / theirs"></option>
        </datalist>

        <FormField
          v-if="profileFields.country_code"
          id="country-code-field-wrapper"
          :class="profile.data.highlight === 'country_code' ? 'settings-field-highlight' : ''"
          :field="profileFields.country_code"
          :label="fieldLabels.country_code"
          help-text="Required for compliance checks."
        >
          <select :id="profileFields.country_code.id" v-model="profileFields.country_code.value" name="country_code" :class="invalidFieldClass(profileFields.country_code, 'form-select')" v-bind="fieldAttrs(profileFields.country_code)">
            <option v-for="option in profileFields.country_code.options || []" :key="option.value || '__empty__'" :value="option.value">{{ option.label }}</option>
          </select>
        </FormField>

        <FormField v-if="profileFields.fasLocale" :field="profileFields.fasLocale" :label="fieldLabels.fasLocale" help-text="Example: en-US">
          <input :id="profileFields.fasLocale.id" v-model="profileFields.fasLocale.value" name="fasLocale" type="text" :class="invalidFieldClass(profileFields.fasLocale)" v-bind="fieldAttrs(profileFields.fasLocale)">
          <datalist id="locale-options"><option v-for="locale in profile.data.localeOptions" :key="locale" :value="locale"></option></datalist>
        </FormField>

        <FormField v-if="profileFields.fasTimezone" :field="profileFields.fasTimezone" :label="fieldLabels.fasTimezone" help-text="IANA timezone like Europe/Madrid">
          <input :id="profileFields.fasTimezone.id" v-model="profileFields.fasTimezone.value" name="fasTimezone" type="text" :class="invalidFieldClass(profileFields.fasTimezone)" v-bind="fieldAttrs(profileFields.fasTimezone)">
          <datalist id="timezone-options"><option v-for="timezoneValue in profile.data.timezoneOptions" :key="timezoneValue" :value="timezoneValue"></option></datalist>
        </FormField>

        <FormField v-if="profileFields.fasWebsiteUrl" input-id="id_fasWebsiteUrl" :field="profileFields.fasWebsiteUrl" :label="fieldLabels.fasWebsiteUrl">
          <ListEditor v-model="profileFields.fasWebsiteUrl.value" v-bind="lists.fasWebsiteUrl" :invalid="hasFieldErrors(profileFields.fasWebsiteUrl)" name="fasWebsiteUrl" input-id="id_fasWebsiteUrl" :label="fieldLabels.fasWebsiteUrl" add-label="Add website URL" add-title="Add another website URL" input-type="url" placeholder="https://example.com" />
        </FormField>

        <FormField v-if="profileFields.fasRssUrl" input-id="id_fasRssUrl" :field="profileFields.fasRssUrl" :label="fieldLabels.fasRssUrl">
          <ListEditor v-model="profileFields.fasRssUrl.value" v-bind="lists.fasRssUrl" :invalid="hasFieldErrors(profileFields.fasRssUrl)" name="fasRssUrl" input-id="id_fasRssUrl" :label="fieldLabels.fasRssUrl" add-label="Add RSS URL" add-title="Add another RSS URL" input-type="url" placeholder="https://example.com/rss.xml" />
        </FormField>

        <small class="form-text text-muted">
          The format is either <strong>username</strong> or <strong>username:server.name</strong> (IRC/Matrix). For Mattermost custom servers use <strong>@username:server.name:team</strong>:
        </small>
        <ul class="mb-2">
          <li>For Mattermost: <strong>{{ chatDefaults.mattermostServer }}</strong> (team <strong>{{ chatDefaults.mattermostTeam }}</strong>)</li>
          <li>For IRC: <strong>{{ chatDefaults.ircServer }}</strong></li>
          <li>For Matrix: <strong>{{ chatDefaults.matrixServer }}</strong></li>
        </ul>

        <FormField v-if="profileFields.fasIRCNick" input-id="id_fasIRCNick" :field="profileFields.fasIRCNick" :label="fieldLabels.fasIRCNick">
          <ListEditor v-model="profileFields.fasIRCNick.value" v-bind="lists.fasIRCNick" :invalid="hasFieldErrors(profileFields.fasIRCNick)" name="fasIRCNick" input-id="id_fasIRCNick" :label="fieldLabels.fasIRCNick" add-label="Add nickname" add-title="Add another chat nickname" />
        </FormField>

        <FormField v-if="profileFields.fasGitHubUsername" class="mt-3" :field="profileFields.fasGitHubUsername" :label="fieldLabels.fasGitHubUsername">
          <div class="input-group">
            <span class="input-group-text">@</span>
            <input :id="profileFields.fasGitHubUsername.id" v-model="profileFields.fasGitHubUsername.value" name="fasGitHubUsername" type="text" :class="invalidFieldClass(profileFields.fasGitHubUsername)" v-bind="fieldAttrs(profileFields.fasGitHubUsername)">
          </div>
        </FormField>

        <FormField v-if="profileFields.fasGitLabUsername" :field="profileFields.fasGitLabUsername" :label="fieldLabels.fasGitLabUsername">
          <div class="input-group">
            <span class="input-group-text">@</span>
            <input :id="profileFields.fasGitLabUsername.id" v-model="profileFields.fasGitLabUsername.value" name="fasGitLabUsername" type="text" :class="invalidFieldClass(profileFields.fasGitLabUsername)" v-bind="fieldAttrs(profileFields.fasGitLabUsername)">
          </div>
        </FormField>
      </div>

      <div class="d-flex justify-content-end"><button type="submit" class="btn btn-primary" title="Save profile changes" :disabled="submitting">Save</button></div>
    </form>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(profile)" />

    <VueModal
      v-if="avatarModalOpen"
      id="avatar-modal"
      title="Change avatar"
      dialog-style="max-width: 520px;"
      footer-class="justify-content-between"
      @close="avatarModalOpen = false"
    >
      <SectionNotices :notices="avatarDialog.notices" />
      <div class="d-flex align-items-center mb-3">
        <div style="width: 96px; height: 96px;"><img :src="profile.data.avatarUrl" class="img-fluid rounded-circle" style="width:96px;height:96px;object-fit:cover;" alt="Avatar"></div>
        <div class="ms-3">
          <div><strong>Source:</strong> {{ avatarProvider.label }}</div>
          <div v-if="avatarProvider.manageUrl && !profile.data.avatarIsPrivate" class="mt-1"><a :href="avatarProvider.manageUrl" target="_blank" rel="noopener">Change it on {{ avatarProvider.label }}</a></div>
        </div>
      </div>
      <form id="avatar-upload-form" @submit.prevent="changeAvatar(bootstrap.routeConfig.avatarUploadUrl, 'Avatar updated.', $event)">
        <FormField input-id="id_avatar_upload" label="Upload an image instead">
          <input id="id_avatar_upload" name="avatar" type="file" accept="image/*" class="form-control" required>
        </FormField>
      </form>
      <button v-if="profile.data.avatarProvider === 'local'" type="button" class="btn btn-outline-danger" title="Remove uploaded avatar" :disabled="submitting" @click="changeAvatar(bootstrap.routeConfig.avatarDeleteUrl, 'Avatar deleted.')">Delete local avatar</button>
      <template #footer>
        <button type="button" class="btn btn-outline-secondary m-0" @click="avatarModalOpen = false">Cancel</button>
        <button type="submit" form="avatar-upload-form" class="btn btn-primary m-0" title="Upload a new avatar" :disabled="submitting">Upload</button>
      </template>
    </VueModal>
  </div>
</template>
