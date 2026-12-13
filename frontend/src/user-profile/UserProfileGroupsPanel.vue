<script setup lang="ts">
import { plural } from "../shared/plural";
import { fillUrlTemplate, groupDetailUrl } from "../shared/urlTemplates";

import type { UserProfileGroupsBootstrap } from "./types";

const props = defineProps<{
  bootstrap: UserProfileGroupsBootstrap;
  agreementsUrlTemplate: string;
  agreementDetailUrlTemplate: string;
}>();

function agreementSettingsUrl(agreementCn: string): string {
  return fillUrlTemplate(props.agreementsUrlTemplate, "__agreement_cn__", agreementCn);
}

function agreementDetailUrl(agreementCn: string): string {
  return fillUrlTemplate(props.agreementDetailUrlTemplate, "__agreement_cn__", agreementCn);
}
</script>

<template>
  <ul class="list-group profile-memberships" data-user-profile-groups-root-vue>
    <li class="list-group-item profile-memberships-header text-end">
      <strong>
        {{ bootstrap.groups.length }} {{ plural(bootstrap.groups.length, "Group") }}
        <template v-if="bootstrap.agreements.length">, {{ bootstrap.agreements.length }} Signed {{ plural(bootstrap.agreements.length, "Agreement") }}</template>
        <template v-if="bootstrap.missing_agreements.length">, {{ bootstrap.missing_agreements.length }} Missing {{ plural(bootstrap.missing_agreements.length, "Agreement") }}</template>
      </strong>
    </li>

    <template v-if="bootstrap.groups.length || bootstrap.agreements.length || bootstrap.missing_agreements.length">
      <li
        v-for="agreement in bootstrap.missing_agreements"
        :key="`missing-${agreement.cn}`"
        class="list-group-item d-flex justify-content-between align-items-center"
      >
        <div class="d-flex align-items-center">
          <i class="fas fa-exclamation-triangle profile-group-icon" />
          <div class="profile-group-name">
            <a v-if="bootstrap.is_self" :href="agreementSettingsUrl(agreement.cn)">{{ agreement.cn }}</a>
            <template v-else>{{ agreement.cn }}</template>
            <div v-if="agreement.required_by.length" class="small text-muted">Required for: {{ agreement.required_by.join(', ') }}</div>
          </div>
        </div>
        <span class="badge text-bg-danger">Required</span>
      </li>

      <li
        v-for="agreement in bootstrap.agreements"
        :key="`signed-${agreement}`"
        class="list-group-item d-flex justify-content-between align-items-center"
      >
        <div class="d-flex align-items-center">
          <i class="fa fa-check-circle profile-group-icon" />
          <div class="profile-group-name"><a :href="agreementDetailUrl(agreement)">{{ agreement }}</a></div>
        </div>
        <span class="badge text-bg-success">Signed</span>
      </li>

      <li
        v-for="group in bootstrap.groups"
        :key="`group-${group.cn}`"
        class="list-group-item d-flex justify-content-between align-items-center"
      >
        <div class="d-flex align-items-center">
          <i class="fas fa-users profile-group-icon" />
          <div class="profile-group-name">
            <a :href="groupDetailUrl(group.cn)">{{ group.cn }}</a>
          </div>
        </div>
        <span v-if="group.role === 'sponsor'" class="badge text-bg-primary">Team Lead</span>
        <span v-else class="badge text-bg-secondary">Member</span>
      </li>
    </template>

    <li v-else class="list-group-item text-muted text-center py-5">
      {{ bootstrap.username }} has no group memberships
    </li>
  </ul>
</template>
