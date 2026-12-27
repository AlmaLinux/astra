<script setup lang="ts">
import { computed } from "vue";

import GuardedButton from "../shared/components/GuardedButton.vue";
import { fillUrlTemplate, groupDetailUrl } from "../shared/urlTemplates";
import SectionNotices from "./SectionNotices.vue";
import SettingsCard from "./SettingsCard.vue";
import UnsavedElsewhere from "./UnsavedElsewhere.vue";
import { useSettingsPage } from "./useSettingsPage";

const page = useSettingsPage();
const { bootstrap, submitting } = page;
const agreements = page.section("agreements");

const present = computed(() => page.tabs.value.includes("agreements") && agreements.data !== undefined);

function agreementDetailUrl(agreementCn: string): string {
  return fillUrlTemplate(bootstrap.routeConfig.agreementDetailUrlTemplate, "__agreement_cn__", agreementCn);
}

async function signAgreement(event: Event): Promise<void> {
  const result = await page.submitSettings<{ already_signed: boolean }>(bootstrap.routeConfig.agreementSignUrl, event, null, agreements);
  if (result === null || page.followReturnTarget()) {
    return;
  }
  // Signing from the detail view lands back on the agreements list, as the old form redirect did.
  window.history.replaceState({}, "", bootstrap.routeConfig.agreementsUrl);
  await page.reloadWith(agreements, [
    result.already_signed
      ? { level: "info", text: "You have already signed this agreement." }
      : { level: "success", text: "Agreement signed." },
  ]);
}
</script>

<template>
  <div v-if="present" class="tab-pane" :class="{ active: page.activeTab.value === 'agreements' }" data-settings-tab-pane="agreements">
    <SettingsCard v-if="agreements.data?.agreement" :title="agreements.data.agreement.cn">
      <SectionNotices :notices="agreements.notices" />
      <div class="mb-2"><span class="badge" :class="agreements.data.agreement.signed ? 'text-bg-success' : 'text-bg-danger'">{{ agreements.data.agreement.signed ? 'Signed' : 'Not signed' }}</span></div>
      <div v-if="agreements.data.agreement.groups.length" class="mb-3"><strong>Required for:</strong> <span v-for="(groupName, index) in agreements.data.agreement.groups" :key="groupName"><a :href="groupDetailUrl(groupName)">{{ groupName }}</a><span v-if="index < agreements.data.agreement.groups.length - 1">, </span></span></div>
      <!-- eslint-disable-next-line vue/no-v-html -- sanitised server-side by render_agreement_markdown -->
      <div class="mb-3" data-agreement-description v-html="agreements.data.agreement.descriptionHtml"></div>
      <form novalidate @submit.prevent="signAgreement">
        <input type="hidden" name="cn" :value="agreements.data.agreement.cn">
        <button v-if="!agreements.data.agreement.signed" type="submit" class="btn btn-primary" title="Sign this agreement" :disabled="submitting">Sign</button>
        <GuardedButton v-else type="button" class="btn btn-outline-secondary" blocked-reason="You have already signed this agreement." title="Signed">Signed</GuardedButton>
      </form>
      <div class="mt-3"><a :href="bootstrap.routeConfig.agreementsUrl">Back to agreements</a></div>
    </SettingsCard>
    <SettingsCard v-else title="Agreements">
      <SectionNotices :notices="agreements.notices" />
      <div v-if="agreements.data?.agreements.length" class="table-responsive">
        <table class="table table-sm table-hover mb-0">
          <tbody>
            <tr v-for="agreementItem in agreements.data?.agreements || []" :key="agreementItem.cn">
              <td>
                <div>
                  <div class="d-flex align-items-center"><strong>{{ agreementItem.cn }}</strong><span class="badge ms-2" :class="agreementItem.signed ? 'text-bg-success' : 'text-bg-danger'">{{ agreementItem.signed ? 'Signed' : 'Not signed' }}</span></div>
                  <div v-if="!agreementItem.signed && agreementItem.groups.length" class="text-muted small mt-1">Required for: <span v-for="(groupName, index) in agreementItem.groups" :key="groupName"><a :href="groupDetailUrl(groupName)">{{ groupName }}</a><span v-if="index < agreementItem.groups.length - 1">, </span></span></div>
                </div>
              </td>
              <td class="text-end" style="white-space: nowrap;">
                <a class="btn btn-sm btn-outline-secondary" :href="agreementDetailUrl(agreementItem.cn)" title="View agreement details">View agreement</a>
                <form v-if="!agreementItem.signed" class="d-inline ms-1" novalidate @submit.prevent="signAgreement">
                  <input type="hidden" name="cn" :value="agreementItem.cn">
                  <button type="submit" class="btn btn-sm btn-primary" title="Sign this agreement" :disabled="submitting">Sign</button>
                </form>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="text-muted mb-0">No enabled agreements.</p>
    </SettingsCard>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(agreements)" />
  </div>
</template>
