<script setup lang="ts">
import { computed, nextTick, onMounted } from "vue";

import FormField from "../shared/components/FormField.vue";
import { fieldAttrs } from "../shared/serverForm";
import { fieldsByName, invalidFieldClass } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import SectionNotices from "./SectionNotices.vue";
import SettingsCard from "./SettingsCard.vue";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { useSettingsPage } from "./useSettingsPage";

const page = useSettingsPage();
const { bootstrap, submitting, identity } = page;

const profile = page.section("profile", (data) => ({ profile: data.form }));

const fieldLabels: Record<string, string> = {
  givenname: "First name",
  sn: "Last name",
  country_code: "Country of residence",
  fasPronoun: "Pronouns",
  fasLocale: "Locale",
  fasTimezone: "Timezone",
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
            help-text="Where you live now, not your nationality. We ask because US sanctions rules apply to the Foundation."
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

        <template #footer>
          <button type="submit" class="btn btn-primary" title="Save profile changes" :disabled="submitting">Save profile</button>
        </template>
      </SettingsCard>
    </form>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(profile)" />
  </div>
</template>
