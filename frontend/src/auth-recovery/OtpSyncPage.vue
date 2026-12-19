<script setup lang="ts">
import { onMounted } from "vue";

import ServerFormFields from "../shared/components/ServerFormFields.vue";
import { useAnonymousForm } from "../shared/composables/useAnonymousForm";
import { useFormValidation } from "../shared/composables/useFormValidation";
import type { AuthRecoveryFormPageBootstrap } from "./types";

const props = defineProps<{
  bootstrap: AuthRecoveryFormPageBootstrap;
}>();

const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();
const { page, isLoading, loadError, isSubmitting, load, submit } = useAnonymousForm(props.bootstrap.apiUrl, props.bootstrap.csrfToken);

const fieldLabels: Record<string, string> = {
  username: "Username",
  password: "Password",
  first_code: "First OTP",
  second_code: "Second OTP",
  token: "Token ID",
};
const fieldHelpTexts: Record<string, string> = {
  token: "Optional. Leave empty to sync the default token.",
};

onMounted(() => load());

async function onSubmit(event: Event): Promise<void> {
  if (!validateForm(event.target as HTMLFormElement)) {
    return;
  }
  const result = await submit();
  if (result.ok) {
    window.location.assign(props.bootstrap.loginUrl);
  }
}
</script>

<template>
  <div data-auth-recovery-otp-sync-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-7">
        <div class="card card-primary">
          <div v-if="isLoading" class="card-body text-muted">Loading OTP sync form...</div>
          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger mb-0" role="alert">{{ loadError }}</div>
          </div>
          <form v-else-if="page" novalidate @submit.prevent="onSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <div class="card-body">
              <h2 class="h4 mb-3">Synchronize OTP Token</h2>
              <p class="text-muted">Enter two consecutive OTP codes from your authenticator device.</p>

              <ServerFormFields :form="page.form" :labels="fieldLabels" :help-texts="fieldHelpTexts" />
            </div>

            <div class="card-footer d-flex justify-content-between align-items-center">
              <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
              <button type="submit" class="btn btn-primary" title="Synchronize token" :disabled="isSubmitting">Synchronize token</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>
