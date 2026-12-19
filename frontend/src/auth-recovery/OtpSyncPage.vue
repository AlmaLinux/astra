<script setup lang="ts">
import ServerFormFields from "../shared/components/ServerFormFields.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import type { AuthRecoveryFormPageBootstrap } from "./types";

const props = defineProps<{
  bootstrap: AuthRecoveryFormPageBootstrap;
}>();

const { onNativeSubmit, onFieldBlur, onFieldInput } = useFormValidation();
const payload = props.bootstrap.payload;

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
</script>

<template>
  <div data-auth-recovery-otp-sync-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-7">
        <div class="card card-primary">
          <form :action="bootstrap.submitUrl" method="post" novalidate @submit="onNativeSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <input type="hidden" name="csrfmiddlewaretoken" :value="bootstrap.csrfToken || ''">

            <div class="card-body">
              <h2 class="h4 mb-3">Synchronize OTP Token</h2>
              <p class="text-muted">Enter two consecutive OTP codes from your authenticator device.</p>

              <ServerFormFields :form="payload.form" :labels="fieldLabels" :help-texts="fieldHelpTexts" />
            </div>

            <div class="card-footer d-flex justify-content-between align-items-center">
              <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
              <button type="submit" class="btn btn-primary" title="Synchronize token">Synchronize token</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>