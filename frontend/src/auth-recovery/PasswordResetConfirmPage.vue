<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import ServerFormFields from "../shared/components/ServerFormFields.vue";
import { useAnonymousForm } from "../shared/composables/useAnonymousForm";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { passwordRules } from "../shared/passwordRules";
import type { PasswordResetConfirmBootstrap } from "./types";

const props = defineProps<{
  bootstrap: PasswordResetConfirmBootstrap;
}>();

const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();
const { page, isLoading, loadError, isSubmitting, load, submit } = useAnonymousForm<{ username: string; has_otp: boolean }>(
  props.bootstrap.apiUrl,
  props.bootstrap.csrfToken,
);

// A failed attempt may have changed the password, which invalidates the link; the server answers
// with a fresh one for the retry.
const token = ref(new URLSearchParams(window.location.search).get("token") ?? "");
const query = computed(() => `?${new URLSearchParams({ token: token.value })}`);

const fieldLabels: Record<string, string> = {
  password: "New password",
  password_confirm: "Confirm new password",
  otp: "OTP code",
};
const fieldHelpTexts = computed<Record<string, string>>(() => ({
  password: passwordRules(page.value?.form, "password"),
  otp: page.value?.has_otp
    ? "Required because two-factor authentication is enabled for this account."
    : "Only required if your account has two-factor authentication enabled.",
}));

onMounted(() => load(query.value));

async function onSubmit(event: Event): Promise<void> {
  if (!validateForm(event.target as HTMLFormElement)) {
    return;
  }
  const result = await submit<{ token?: string }>(query.value);
  if (result.ok) {
    window.location.assign(props.bootstrap.loginUrl);
  } else if (result.data?.token) {
    token.value = result.data.token;
  }
}
</script>

<template>
  <div data-auth-recovery-password-reset-confirm-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-7">
        <div class="card card-primary">
          <div v-if="isLoading" class="card-body text-muted">Loading password reset confirmation form...</div>
          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger" role="alert">{{ loadError }}</div>
            <a :href="bootstrap.resetUrl" class="btn btn-outline-primary" title="Request a new password reset link">Request a new link</a>
            <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
          </div>
          <form v-else-if="page" novalidate @submit.prevent="onSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <div class="card-body">
              <h2 class="h4 mb-3">Set a new password</h2>
              <p>Choose a new password for <strong>{{ page.username }}</strong>.</p>

              <ServerFormFields :form="page.form" :labels="fieldLabels" :help-texts="fieldHelpTexts" />
            </div>

            <div class="card-footer d-flex justify-content-between align-items-center">
              <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
              <button type="submit" class="btn btn-primary" title="Update password" :disabled="isSubmitting">Update password</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>
