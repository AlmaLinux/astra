<script setup lang="ts">
import { computed } from "vue";

import GuardedButton from "../shared/components/GuardedButton.vue";
import { fillUrlTemplate, groupDetailUrl } from "../shared/urlTemplates";
import AgreementBadge from "./AgreementBadge.vue";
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
      <div class="mb-2"><AgreementBadge :signed="agreements.data.agreement.signed" :required="agreements.data.agreement.required" /></div>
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
      <!-- No Sign here: people see an agreement before they sign it, on its own page. -->
      <template #flush>
        <div v-if="agreements.notices.length" class="card-body pb-0">
          <SectionNotices :notices="agreements.notices" />
        </div>
        <ul class="list-group list-group-flush">
          <li v-for="item in agreements.data?.agreements || []" :key="item.cn" class="list-group-item d-flex flex-column flex-sm-row justify-content-between align-items-sm-center gap-2 py-3">
            <div>
              <div class="d-flex justify-content-between justify-content-sm-start align-items-start gap-2">
                <strong class="text-break">{{ item.cn }}</strong>
                <AgreementBadge :signed="item.signed" :required="item.required" />
              </div>
              <div v-if="item.groups.length" class="text-muted small mt-1">Needed for <span v-for="(groupName, index) in item.groups" :key="groupName"><a :href="groupDetailUrl(groupName)">{{ groupName }}</a><span v-if="index < item.groups.length - 1">, </span></span></div>
            </div>
            <a class="btn btn-sm align-self-start align-self-sm-center flex-shrink-0" :class="item.signed ? 'btn-outline-secondary' : 'btn-outline-primary'" :href="agreementDetailUrl(item.cn)">{{ item.signed ? 'View' : 'Read and sign' }}</a>
          </li>
          <li v-if="!agreements.data?.agreements.length" class="list-group-item text-muted">No enabled agreements.</li>
        </ul>
      </template>
    </SettingsCard>
    <UnsavedElsewhere :sections="page.unsavedElsewhere(agreements)" />
  </div>
</template>
