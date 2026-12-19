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
  username_or_email: "Username or email",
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
  <div data-auth-recovery-password-reset-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-6">
        <div class="card card-primary">
          <div v-if="isLoading" class="card-body text-muted">Loading password reset form...</div>
          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger mb-0" role="alert">{{ loadError }}</div>
          </div>
          <form v-else-if="page" novalidate @submit.prevent="onSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <div class="card-body">
              <h2 class="h4 mb-3">Reset password</h2>
              <p class="text-muted">Enter the username or email address for your account. We will send you a password reset link if the account exists.</p>

              <ServerFormFields :form="page.form" :labels="fieldLabels" />
            </div>

            <div class="card-footer d-flex justify-content-between align-items-center">
              <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
              <button type="submit" class="btn btn-primary" title="Send password reset email" :disabled="isSubmitting">Send reset email</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>
