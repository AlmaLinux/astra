<script setup lang="ts">
import { fillUrlTemplate, groupDetailUrl } from "../shared/urlTemplates";

import type { UserProfileGroupsBootstrap } from "./types";

const props = defineProps<{
  bootstrap: UserProfileGroupsBootstrap;
  agreementsUrlTemplate: string;
  agreementDetailUrlTemplate: string;
  groupsUrl: string;
}>();

function agreementSettingsUrl(agreementCn: string): string {
  return fillUrlTemplate(props.agreementsUrlTemplate, "__agreement_cn__", agreementCn);
}

function agreementDetailUrl(agreementCn: string): string {
  return fillUrlTemplate(props.agreementDetailUrlTemplate, "__agreement_cn__", agreementCn);
}
</script>

<template>
  <div class="card profile-memberships" data-user-profile-groups-root-vue>
    <div class="card-header">
      <h3 class="card-title">Groups</h3>
      <!-- me-0 lines the count up with the badges in the rows below. -->
      <div class="card-tools me-0">
        <span class="badge text-bg-secondary">{{ bootstrap.groups.length }}</span>
      </div>
    </div>

    <ul class="list-group list-group-flush">
      <li
        v-for="agreement in bootstrap.missing_agreements"
        :key="`missing-${agreement.cn}`"
        class="list-group-item d-flex justify-content-between align-items-center gap-2"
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
        v-for="group in bootstrap.groups"
        :key="`group-${group.cn}`"
        class="list-group-item d-flex justify-content-between align-items-center gap-2"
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

      <li v-if="!bootstrap.groups.length" class="list-group-item text-muted">
        <template v-if="bootstrap.is_self">You are not in any group yet. <a :href="groupsUrl">Browse groups</a></template>
        <template v-else>{{ bootstrap.username }} is not in any group.</template>
      </li>
    </ul>

    <ul v-if="bootstrap.agreements.length" class="card-footer list-unstyled mb-0">
      <li
        v-for="agreement in bootstrap.agreements"
        :key="`signed-${agreement}`"
        class="d-flex justify-content-between align-items-center gap-2 py-1"
      >
        <div class="d-flex align-items-center">
          <i class="far fa-file-alt profile-group-icon" />
          <span class="profile-group-name fw-normal small">Agreement: <a :href="agreementDetailUrl(agreement)">{{ agreement }}</a></span>
        </div>
        <span class="badge text-bg-success">Signed</span>
      </li>
    </ul>
  </div>
</template>
