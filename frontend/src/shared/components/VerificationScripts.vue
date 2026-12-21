<script setup lang="ts">
import { computed } from "vue";

import type { VerificationScriptUrls } from "../electionVerification";

const props = defineProps<{
  urls: VerificationScriptUrls;
}>();

const scripts = computed(() => [
  {
    name: "verify-ballot-hash.py",
    localUrl: props.urls.verifyBallotHashUrl,
    purpose: "your receipt details produce the receipt code you were given. It says nothing about what the server stored.",
  },
  {
    name: "verify-ballot-chain.py",
    localUrl: props.urls.verifyBallotChainUrl,
    purpose:
      "the published ballots form one unbroken chain that matches the recorded start and close, and your own ballot is in it with the ranking and weight you cast.",
  },
  {
    name: "verify-audit-log.py",
    localUrl: props.urls.verifyAuditLogUrl,
    purpose: "the published audit log matches what was recorded in Rekor under Astra's key.",
  },
  {
    name: "verify-tally.py",
    localUrl: props.urls.verifyTallyUrl,
    purpose:
      "recounts a version 2.0 election from the published files and checks every published step against the rule.",
  },
]);
</script>

<template>
  <p>Each script is listed with the copy in the project repository at the commit this site runs, and the local download.</p>
  <ul>
    <li v-for="script in scripts" :key="script.name">
      <code>{{ script.name }}</code>
      (<a :href="`${urls.sourceUrl}astra_app/core/static/${script.name}`" target="_blank" rel="noopener noreferrer">repository</a>,
      <a :href="script.localUrl">download</a>):
      {{ script.purpose }}
    </li>
  </ul>
  <p>
    The scripts run on your computer. Only <code>verify-audit-log.py</code> contacts a server (Rekor); you can set <code>verify_rekor_online = False</code> to skip that, but the result is then only a local consistency check.
    A script downloaded from the site it audits proves little: take them from the project repository.
  </p>
</template>
