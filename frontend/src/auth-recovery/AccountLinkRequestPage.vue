<script setup lang="ts">
import { onMounted } from "vue";

import ServerFormFields from "../shared/components/ServerFormFields.vue";
import { useAnonymousForm } from "../shared/composables/useAnonymousForm";
import { useFormValidation } from "../shared/composables/useFormValidation";
import type { AccountLinkRequestBootstrap } from "./types";

const props = defineProps<{
  bootstrap: AccountLinkRequestBootstrap;
}>();

const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();
const { page, isLoading, loadError, isSubmitting, load, submit } = useAnonymousForm(props.bootstrap.apiUrl, props.bootstrap.csrfToken);

const fieldLabels: Record<string, string> = {
  username_or_email: "Username or email",
};

const text = {
  "password-reset": {
    loading: "Loading password reset form...",
    heading: "Reset password",
    intro: "Enter the username or email address for your account. We will send you a password reset link if the account exists.",
    submit: "Send reset email",
    submitTitle: "Send password reset email",
  },
  "browser-approval": {
    loading: "Loading browser approval form...",
    heading: "Approve this browser",
    intro:
      "Enter the username or email address for your account. If the account exists, we will send a link that approves a browser to sign in. Your password stays the same.",
    submit: "Send approval link",
    submitTitle: "Send browser approval email",
  },
}[props.bootstrap.purpose];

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
  <div v-bind="{ [`data-auth-recovery-${bootstrap.purpose}-shell`]: '' }">
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-6">
        <div class="card card-primary">
          <div v-if="isLoading" class="card-body text-muted">{{ text.loading }}</div>
          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger mb-0" role="alert">{{ loadError }}</div>
          </div>
          <form v-else-if="page" novalidate @submit.prevent="onSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <div class="card-body">
              <h2 class="h4 mb-3">{{ text.heading }}</h2>
              <p class="text-muted">{{ text.intro }}</p>

              <ServerFormFields :form="page.form" :labels="fieldLabels" />
            </div>

            <div class="card-footer d-flex justify-content-between align-items-center">
              <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
              <button type="submit" class="btn btn-primary" :title="text.submitTitle" :disabled="isSubmitting">{{ text.submit }}</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>
