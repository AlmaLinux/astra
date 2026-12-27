<script setup lang="ts">
// The second two-factor dialog: load the new secret into an app, then prove it with a code. The setup
// link and QR code hold that secret, so they live only as long as this dialog is mounted.
import { ref } from "vue";

import { copyToClipboard } from "../shared/clipboard";
import FormField from "../shared/components/FormField.vue";
import VueModal from "../shared/components/VueModal.vue";
import { findField, invalidFieldClass } from "./fields";
import FormAlerts from "./FormAlerts.vue";
import TwoFactorWarning from "./TwoFactorWarning.vue";
import type { SettingsForm, SettingsOtpEnrollment } from "./types";

const props = defineProps<{
  enrollment: SettingsOtpEnrollment;
  form: SettingsForm;
  turnsOnTwoFactor: boolean;
  submitting: boolean;
}>();

defineEmits<{
  (event: "close"): void;
  (event: "confirm", submitEvent: Event): void;
}>();

const copied = ref<boolean | null>(null);

async function copySetupLink(): Promise<void> {
  copied.value = await copyToClipboard(props.enrollment.otp_uri);
}
</script>

<template>
  <VueModal id="otp-modal" title="Add an authenticator" static-backdrop footer-class="justify-content-between" @close="$emit('close')">
    <TwoFactorWarning v-if="turnsOnTwoFactor" />
    <div class="d-flex flex-column flex-sm-row align-items-start gap-3 mb-3">
      <img id="otp-qrcode" class="border rounded bg-white p-2 align-self-center align-self-sm-start" width="200" height="200" alt="OTP QR code" :src="`data:image/png;base64,${enrollment.otp_qr_png_b64}`">
      <div>
        <p class="fw-bold mb-1">1. Scan this code</p>
        <p class="text-muted">Use an authenticator app such as FreeOTP or Aegis.</p>
        <p class="small mb-1">Cannot scan it?</p>
        <button type="button" class="btn btn-sm btn-outline-secondary" title="Copy the setup link" @click="copySetupLink">
          <i class="fa fa-copy me-1" aria-hidden="true"></i>Copy setup link
        </button>
        <div class="small mt-1" role="status">{{ copied ? "Setup link copied." : "" }}</div>
      </div>
    </div>
    <FormField v-if="copied === false" input-id="otp-uri" label="Setup link" help-text="It could not be copied for you. Select it and copy it.">
      <input id="otp-uri" class="form-control" readonly :value="enrollment.otp_uri" @focus="($event.target as HTMLInputElement).select()">
    </FormField>
    <form id="otp-confirm-form" novalidate class="m-0" @submit.prevent="$emit('confirm', $event)">
      <FormField class="mb-0" :field="findField(form, 'code')" label="2. Enter the 6-digit code it shows" :required="false">
        <input :id="findField(form, 'code')?.id || 'id_confirm-code'" name="confirm-code" type="text" inputmode="numeric" autocomplete="one-time-code" :class="invalidFieldClass(findField(form, 'code'))">
      </FormField>
      <FormAlerts :form="form" />
    </form>
    <template #footer>
      <button type="button" class="btn btn-outline-secondary" title="Close dialog without enabling" @click="$emit('close')">Cancel</button>
      <button type="submit" form="otp-confirm-form" class="btn btn-primary" :disabled="submitting">{{ turnsOnTwoFactor ? "Turn on two-factor" : "Add authenticator" }}</button>
    </template>
  </VueModal>
</template>
