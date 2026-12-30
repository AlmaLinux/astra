<script setup lang="ts">
import { computed, onMounted } from "vue";

import ServerFormFields from "../shared/components/ServerFormFields.vue";
import { useAnonymousForm } from "../shared/composables/useAnonymousForm";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { passwordRules } from "../shared/passwordRules";
import type { AuthRecoveryFormPageBootstrap } from "./types";

const props = defineProps<{
  bootstrap: AuthRecoveryFormPageBootstrap;
}>();

const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();
const { page, isLoading, loadError, isSubmitting, load, submit } = useAnonymousForm(props.bootstrap.apiUrl, props.bootstrap.csrfToken);

const fieldLabels: Record<string, string> = {
  username: "Username",
  current_password: "Current password",
  otp: "OTP code",
  new_password: "New password",
  confirm_new_password: "Confirm new password",
};

const fieldHelpTexts = computed<Record<string, string>>(() => ({
  new_password: passwordRules(page.value?.form, "new_password"),
}));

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
  <div data-auth-recovery-password-expired-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-7">
        <div class="card card-primary">
          <div v-if="isLoading" class="card-body text-muted">Loading password expiry form...</div>
          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger mb-0" role="alert">{{ loadError }}</div>
          </div>
          <form v-else-if="page" novalidate @submit.prevent="onSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <div class="card-body">
              <h2 class="h4 mb-3">You must change your password</h2>

              <ServerFormFields :form="page.form" :labels="fieldLabels" :help-texts="fieldHelpTexts" />
            </div>

            <div class="card-footer d-flex justify-content-between align-items-center">
              <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
              <button type="submit" class="btn btn-primary" title="Change password" :disabled="isSubmitting">Change password</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>
