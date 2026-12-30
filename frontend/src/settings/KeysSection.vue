<script setup lang="ts">
import { computed } from "vue";

import FormField from "../shared/components/FormField.vue";
import ListEditor from "../shared/components/ListEditor.vue";
import type { ListOptions } from "../shared/listValue";
import { fieldsByName, hasFieldErrors } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import SectionNotices from "./SectionNotices.vue";
import SettingsCard from "./SettingsCard.vue";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { useSettingsPage } from "./useSettingsPage";

const page = useSettingsPage();
const { bootstrap, submitting } = page;
const lists: Record<string, ListOptions> = { fasGPGKeyId: {}, ipasshpubkey: {} };
const keys = page.section("keys", (data) => ({ keys: data.form }), lists);

const fieldLabels: Record<string, string> = {
  fasGPGKeyId: "GPG key IDs",
  ipasshpubkey: "SSH public keys",
};

const keysFields = computed(() => fieldsByName(keys.data.form));
</script>

<template>
  <div class="tab-pane" :class="{ active: page.activeTab.value === 'keys' }" data-settings-tab-pane="keys">
    <form novalidate class="m-0" @submit.prevent="page.saveTab(keys, $event, bootstrap.routeConfig.keysSubmitUrl, keys.data.form, fieldLabels, 'Keys saved.')">
      <SettingsCard title="SSH &amp; GPG keys">
        <SectionNotices :notices="keys.notices" />
        <FormAlerts :form="keys.data.form" :labels="fieldLabels" />

        <FormField v-if="keysFields.fasGPGKeyId" input-id="id_fasGPGKeyId" :field="keysFields.fasGPGKeyId" :label="fieldLabels.fasGPGKeyId">
          <ListEditor v-model="keysFields.fasGPGKeyId.value" v-bind="lists.fasGPGKeyId" :invalid="hasFieldErrors(keysFields.fasGPGKeyId)" :refused-lines="keys.data.form.refusedLines?.fasGPGKeyId" name="fasGPGKeyId" input-id="id_fasGPGKeyId" :label="fieldLabels.fasGPGKeyId" add-label="Add GPG key ID" add-title="Add another GPG key ID" placeholder="Key ID" />
        </FormField>

        <FormField v-if="keysFields.ipasshpubkey" input-id="id_ipasshpubkey" :field="keysFields.ipasshpubkey" :label="fieldLabels.ipasshpubkey">
          <ListEditor v-model="keysFields.ipasshpubkey.value" v-bind="lists.ipasshpubkey" :invalid="hasFieldErrors(keysFields.ipasshpubkey)" :refused-lines="keys.data.form.refusedLines?.ipasshpubkey" name="ipasshpubkey" input-id="id_ipasshpubkey" :label="fieldLabels.ipasshpubkey" add-label="Add SSH key" add-title="Add another SSH key" input-type="textarea" placeholder="Paste a key" />
        </FormField>

        <template #footer>
          <button type="submit" class="btn btn-primary" title="Save key settings" :disabled="submitting">Save</button>
        </template>
      </SettingsCard>
    </form>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(keys)" />
  </div>
</template>
