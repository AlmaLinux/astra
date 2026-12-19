<script setup lang="ts">
import ServerFormFields from "../shared/components/ServerFormFields.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import type { RegisterActivateBootstrap } from "./types";

const props = defineProps<{
  bootstrap: RegisterActivateBootstrap;
}>();

const { onNativeSubmit, onFieldBlur, onFieldInput } = useFormValidation();
const payload = props.bootstrap.payload;

const fieldLabels: Record<string, string> = {
  password: "Password",
  password_confirm: "Confirm password",
};
const fieldHelpTexts: Record<string, string> = {
  password: "Choose a strong password.",
};
</script>

<template>
  <div data-register-activate-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-7">
        <div class="card card-primary">
          <small class="text-muted d-block px-3 pt-2 pb-1">Step 3 of 3: Choose a password</small>

          <form :action="bootstrap.submitUrl" method="post" novalidate @submit="onNativeSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <input type="hidden" name="csrfmiddlewaretoken" :value="bootstrap.csrfToken || ''">
            <div class="card-body">
              <p>Hello <strong>{{ payload.username }}</strong>. To activate your account, please choose a password.</p>

              <ServerFormFields :form="payload.form" :labels="fieldLabels" :help-texts="fieldHelpTexts" />
            </div>
            <div class="card-footer d-flex justify-content-between align-items-center">
              <button type="submit" class="btn btn-primary" title="Activate account and set password">Activate</button>
              <a :href="bootstrap.startOverUrl" class="btn btn-link" title="Return to registration">Start over</a>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>