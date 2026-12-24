<script setup lang="ts">
import { onMounted, ref } from "vue";

import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { errorMessage, getJson, postJson } from "../shared/http";
import type { BrowserApprovalBootstrap } from "./types";

const props = defineProps<{
  bootstrap: BrowserApprovalBootstrap;
}>();

const token = new URLSearchParams(window.location.search).get("token") ?? "";
const url = `${props.bootstrap.apiUrl}?${new URLSearchParams({ token })}`;

const { isLoading, error: loadError, run } = useLatestRequest();
const username = ref("");
const isSubmitting = ref(false);
const submitError = ref("");

onMounted(() =>
  run(
    () => getJson<{ username: string }>(url),
    (payload) => {
      username.value = payload.username;
    },
    (failure) => errorMessage(failure, "Unable to load this page. Please try again."),
  ),
);

async function approve(): Promise<void> {
  isSubmitting.value = true;
  const result = await postJson(url, undefined, undefined, "POST", { "X-CSRFToken": props.bootstrap.csrfToken });
  isSubmitting.value = false;
  if (result.ok) {
    window.location.assign(props.bootstrap.loginUrl);
  } else {
    submitError.value = result.error;
  }
}
</script>

<template>
  <div data-auth-recovery-browser-approval-confirm-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-6">
        <div class="card card-primary">
          <div v-if="isLoading" class="card-body text-muted">Loading browser approval...</div>
          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger" role="alert">{{ loadError }}</div>
            <a :href="bootstrap.requestUrl" class="btn btn-outline-primary" title="Request a new approval link">Request a new link</a>
            <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
          </div>
          <template v-else-if="username">
            <div class="card-body">
              <h2 class="h4 mb-3">Approve this browser</h2>
              <p>
                Approve this browser to sign in to <strong>{{ username }}</strong
                >. You will still need your password.
              </p>
              <div v-if="submitError" class="alert alert-danger mb-0" role="alert">{{ submitError }}</div>
            </div>
            <div class="card-footer d-flex justify-content-between align-items-center">
              <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
              <button type="button" class="btn btn-primary" title="Approve this browser" :disabled="isSubmitting" @click="approve">
                Approve this browser
              </button>
            </div>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>
