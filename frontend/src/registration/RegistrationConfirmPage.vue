<script setup lang="ts">
import { onMounted, ref } from "vue";

import { useAnonymousForm } from "../shared/composables/useAnonymousForm";
import type { RegisterConfirmBootstrap } from "./types";

const props = defineProps<{
  bootstrap: RegisterConfirmBootstrap;
}>();

const { page, isLoading, loadError, isSubmitting, load, submit } = useAnonymousForm<{ username: string }>(
  props.bootstrap.apiUrl,
  props.bootstrap.csrfToken,
);

const query = `?${new URLSearchParams({ username: new URLSearchParams(window.location.search).get("username") ?? "" })}`;
const resendError = ref("");

onMounted(() => load(query));

async function onResend(): Promise<void> {
  resendError.value = "";
  const result = await submit(query);
  if (result.ok) {
    // The server flashed the answer; the reloaded page shows it.
    window.location.reload();
  } else {
    resendError.value = page.value!.form.nonFieldErrors.join(" ");
  }
}
</script>

<template>
  <div data-register-confirm-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-7">
        <div class="card card-primary">
          <div v-if="isLoading" class="card-body text-muted">Loading email validation details...</div>
          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger" role="alert">{{ loadError }}</div>
          </div>
          <div v-else-if="page" class="card-body">
            <small class="text-muted d-block px-3 pt-2 pb-1">Step 2 of 3: Verify your email</small>
            <p>We created the account for <strong>{{ page.username }}</strong>.</p>
            <p>
              Before you can log in, your email address needs to be validated.
              Please check your inbox and click on the link to proceed.
            </p>
            <p class="text-muted">If you can't find the email in a couple minutes, check your spam folder. If it's not there, you can ask for another email below.</p>

            <div v-if="resendError" class="alert alert-danger" role="alert">{{ resendError }}</div>
            <button type="button" class="btn btn-secondary mt-3" title="Resend verification email" :disabled="isSubmitting" @click="onResend">Resend email</button>
          </div>
          <div class="card-footer d-flex justify-content-between">
            <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
