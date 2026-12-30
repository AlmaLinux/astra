<script setup lang="ts">
import { computed, onMounted } from "vue";

import ServerFormFields from "../shared/components/ServerFormFields.vue";
import { useAnonymousForm } from "../shared/composables/useAnonymousForm";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { passwordRules } from "../shared/passwordRules";
import type { RegisterActivateBootstrap } from "./types";

const props = defineProps<{
  bootstrap: RegisterActivateBootstrap;
}>();

const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();
const { page, isLoading, loadError, isSubmitting, load, submit } = useAnonymousForm<{ username: string }>(
  props.bootstrap.apiUrl,
  props.bootstrap.csrfToken,
);

const query = `?${new URLSearchParams({ token: new URLSearchParams(window.location.search).get("token") ?? "" })}`;

const fieldLabels: Record<string, string> = {
  password: "Password",
  password_confirm: "Confirm password",
};
const fieldHelpTexts = computed<Record<string, string>>(() => ({
  password: passwordRules(page.value?.form, "password"),
}));

onMounted(() => load(query));

async function onSubmit(event: Event): Promise<void> {
  if (!validateForm(event.target as HTMLFormElement)) {
    return;
  }
  const result = await submit(query);
  if (result.ok) {
    window.location.assign(props.bootstrap.loginUrl);
  }
}
</script>

<template>
  <div data-register-activate-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-7">
        <div class="card card-primary">
          <small class="text-muted d-block px-3 pt-2 pb-1">Step 3 of 3: Choose a password</small>

          <div v-if="isLoading" class="card-body text-muted">Loading activation form...</div>
          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger" role="alert">{{ loadError }}</div>
            <a :href="bootstrap.startOverUrl" class="btn btn-outline-primary" title="Return to registration">Start over</a>
          </div>
          <form v-else-if="page" novalidate @submit.prevent="onSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <div class="card-body">
              <p>Hello <strong>{{ page.username }}</strong>. To activate your account, please choose a password.</p>

              <ServerFormFields :form="page.form" :labels="fieldLabels" :help-texts="fieldHelpTexts" />
            </div>
            <div class="card-footer d-flex justify-content-between align-items-center">
              <a :href="bootstrap.startOverUrl" class="btn btn-link" title="Return to registration">Start over</a>
              <button type="submit" class="btn btn-primary" title="Activate account and set password" :disabled="isSubmitting">Activate</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>
