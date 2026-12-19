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
  current_password: "Current password",
  otp: "OTP code",
  new_password: "New password",
  confirm_new_password: "Confirm new password",
};
</script>

<template>
  <div data-auth-recovery-password-expired-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-7">
        <div class="card card-primary">
          <form :action="bootstrap.submitUrl" method="post" novalidate @submit="onNativeSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <input type="hidden" name="csrfmiddlewaretoken" :value="bootstrap.csrfToken || ''">

            <div class="card-body">
              <h2 class="h4 mb-3">You must change your password</h2>

              <ServerFormFields :form="payload.form" :labels="fieldLabels" />
            </div>

            <div class="card-footer d-flex justify-content-between align-items-center">
              <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
              <button type="submit" class="btn btn-primary" title="Change password">Change password</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>