<script setup lang="ts">
import { computed } from "vue";

import VerificationScripts from "../shared/components/VerificationScripts.vue";
import { electionAlgorithmUrl } from "../shared/urlTemplates";
import ElectionAlgorithmV1 from "./ElectionAlgorithmV1.vue";
import ElectionAlgorithmV2 from "./ElectionAlgorithmV2.vue";
import type { ElectionAlgorithmBootstrap } from "./types";

const props = defineProps<{
  bootstrap: ElectionAlgorithmBootstrap;
}>();

// One content component per documented version (the server only serves versions it lists).
const VERSION_CONTENT = { "1.0": ElectionAlgorithmV1, "2.0": ElectionAlgorithmV2 } as const;

const content = computed(() => VERSION_CONTENT[props.bootstrap.version as keyof typeof VERSION_CONTENT]);
const otherVersions = computed(() => props.bootstrap.versions.filter((version) => version !== props.bootstrap.version));
// A version that is no longer used for new elections is kept so that its results can still be checked.
const isRetired = computed(() => props.bootstrap.version !== props.bootstrap.versions[props.bootstrap.versions.length - 1]);
</script>

<template>
  <div data-election-algorithm-vue-root>
    <div class="row justify-content-center">
      <div class="col-md-10 col-lg-9">
        <div class="card card-outline card-info">
          <div class="card-header">
            <h3 class="card-title">{{ bootstrap.name }}, version {{ bootstrap.version }}</h3>
          </div>
          <div class="card-body">
            <p data-election-algorithm-version-notice>
              You are reading version {{ bootstrap.version }} of the counting rules. Each election's audit log shows which version counted it.
              Other versions:
              <template v-for="(version, index) in otherVersions" :key="version">
                <span v-if="index > 0">, </span>
                <a :href="electionAlgorithmUrl(version)">version {{ version }}</a>
              </template>.
              <template v-if="isRetired">Version {{ bootstrap.version }} is no longer used for new elections. This page is kept so that results counted with it can still be checked.</template>
            </p>

            <component :is="content" :bootstrap="bootstrap" />

            <h4>Verification scripts</h4>
            <VerificationScripts :urls="bootstrap" />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
