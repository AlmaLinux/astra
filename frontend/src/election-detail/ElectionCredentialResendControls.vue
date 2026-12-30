<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";

import { select2JQuery } from "../shared/browserGlobals";
import GuardedButton from "../shared/components/GuardedButton.vue";
import ElectionEmailSend from "./ElectionEmailSend.vue";
import type { ElectionCredentialResendBootstrap } from "./types";

const props = defineProps<{
  bootstrap: ElectionCredentialResendBootstrap;
}>();

const selectRef = ref<HTMLSelectElement | null>(null);
const username = ref("");
const select2Initialized = ref(false);

const isOpen = computed(() => props.bootstrap.electionStatus === "open");
const singleButtonLabel = computed(() => isOpen.value ? "Send reminder" : "Send email");
const noVotersReason = computed(() => props.bootstrap.eligibleUsernames.length ? "" : "There are no eligible voters to email.");

// --- Select2 integration ---

function initSelect2(): void {
  const el = selectRef.value;
  if (!el || select2Initialized.value) {
    return;
  }

  const jquery = select2JQuery();
  if (jquery === null) {
    return;
  }

  select2Initialized.value = true;

  const $el = jquery(el);
  $el.select2?.({
    width: "100%",
    allowClear: true,
    placeholder: "Select an eligible voter",
  });

  $el.on?.("change select2:select select2:unselect select2:clear", () => {
    const val = $el.val?.();
    username.value = typeof val === "string" ? val : "";
  });
}

function onSelectionChange(event: Event): void {
  const target = event.target as HTMLSelectElement | null;
  username.value = target?.value || "";
}

watch(
  () => props.bootstrap.eligibleUsernames,
  async (usernames) => {
    if (usernames.length > 0 && !select2Initialized.value) {
      await nextTick();
      initSelect2();
    }
  },
  { flush: "post", immediate: true },
);
</script>

<template>
  <div data-election-credential-resend-vue-root>
    <ElectionEmailSend v-slot="{ open, busy, blockedReason }" :bootstrap="bootstrap">
      <div class="d-flex align-items-center" style="gap: .5rem;">
        <div class="d-flex align-items-center" style="gap: .5rem; min-width: 0; flex: 1 1 auto;">
          <label class="visually-hidden" for="resend-credential-username">Username</label>
          <div style="min-width: 0; flex: 1 1 auto;">
            <select
              id="resend-credential-username"
              ref="selectRef"
              name="username"
              class="form-select"
              @change="onSelectionChange"
            >
              <option value=""></option>
              <option v-for="eligibleUsername in bootstrap.eligibleUsernames" :key="eligibleUsername" :value="eligibleUsername">
                {{ eligibleUsername }}
              </option>
            </select>
          </div>
          <GuardedButton
            data-testid="send-reminder-single"
            type="button"
            class="btn btn-outline-primary btn-sm"
            :blocked-reason="blockedReason || (username ? '' : 'Select a voter first.')"
            :busy="busy"
            :title="isOpen ? 'Send a credential reminder to the selected user' : 'Send an email to the selected user'"
            style="white-space: nowrap;"
            @click="open({ mode: 'single', username })"
          >
            {{ singleButtonLabel }}
          </GuardedButton>
        </div>

        <!-- While voting is open the Actions card reminds those who haven't voted. -->
        <div v-if="!isOpen" class="ms-auto flex-shrink-0">
          <GuardedButton
            data-testid="send-reminder-all"
            type="button"
            class="btn btn-outline-primary btn-sm"
            :blocked-reason="blockedReason || noVotersReason"
            :busy="busy"
            title="Send an email to all eligible voters"
            style="white-space: nowrap;"
            @click="open({ mode: 'all', usernames: bootstrap.eligibleUsernames })"
          >
            Send email to all
          </GuardedButton>
        </div>
      </div>
      <!-- A greyed button's tooltip is out of reach on a touch screen. -->
      <p v-if="!isOpen && (blockedReason || noVotersReason)" class="small text-muted mt-2 mb-0">{{ blockedReason || noVotersReason }}</p>
    </ElectionEmailSend>
  </div>
</template>
