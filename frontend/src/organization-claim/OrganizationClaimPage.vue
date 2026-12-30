<script setup lang="ts">
import { ref } from "vue";

import ExternalLink from "../shared/components/ExternalLink.vue";
import { postForm } from "../shared/http";
import { organizationDetailUrl } from "../shared/urlTemplates";
import type { OrganizationClaimBootstrap, OrganizationClaimResponse, OrganizationClaimState } from "./types";

const props = defineProps<{
  bootstrap: OrganizationClaimBootstrap;
}>();

// The API reports when the link stopped working after the page loaded.
const state = ref<OrganizationClaimState>(props.bootstrap.state);
const claimError = ref("");
const isClaiming = ref(false);

async function claim(): Promise<void> {
  if (isClaiming.value) {
    return;
  }
  isClaiming.value = true;
  claimError.value = "";
  const result = await postForm<OrganizationClaimResponse>(
    props.bootstrap.apiUrl,
    new FormData(),
    "Unable to claim this organization right now.",
  );
  if (result.ok && result.data?.organization_id) {
    window.location.assign(organizationDetailUrl(result.data.organization_id));
    return;
  }
  isClaiming.value = false;
  if (result.data?.state) {
    state.value = result.data.state;
    return;
  }
  claimError.value = result.error;
}
</script>

<template>
  <div data-organization-claim-vue-root>
    <div class="row">
      <div class="col-lg-8">
        <div class="card">
          <div class="card-body">
            <template v-if="state === 'invalid'">
              <div class="alert alert-warning">
                <strong class="d-block">This claim link no longer works.</strong>
                It may be old or incomplete. Try the newest email, or ask the Membership Committee for a new link.
              </div>
              <a class="btn btn-outline-primary" :href="`mailto:${bootstrap.membershipCommitteeEmail}`">Contact the committee</a>
            </template>

            <template v-else-if="state === 'own'">
              <div class="alert alert-success fw-bold">You already represent {{ bootstrap.organizationName }}.</div>
              <a class="btn btn-primary" :href="organizationDetailUrl(bootstrap.organizationId)">Open the organization</a>
            </template>

            <template v-else>
              <p>
                Claim this organization to become its representative.
                As the representative, you will be able to manage the organization's sponsorship and vote on its behalf.
              </p>

              <dl class="row mb-4">
                <dt class="col-sm-4">Organization</dt>
                <dd class="col-sm-8">{{ bootstrap.organizationName }}</dd>

                <dt class="col-sm-4">Website</dt>
                <dd class="col-sm-8">
                  <ExternalLink v-if="bootstrap.organizationWebsite" :url="bootstrap.organizationWebsite" />
                  <template v-else>Not provided.</template>
                </dd>

                <dt class="col-sm-4">Contact email</dt>
                <dd class="col-sm-8">{{ bootstrap.organizationContactEmail || 'Not provided.' }}</dd>
              </dl>

              <div v-if="claimError" class="alert alert-danger" role="alert">{{ claimError }}</div>

              <button
                type="button"
                class="btn btn-primary"
                data-claim-action="claim"
                :disabled="isClaiming"
                @click="claim"
              >Claim organization</button>
            </template>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
