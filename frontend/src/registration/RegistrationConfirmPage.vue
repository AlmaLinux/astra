<script setup lang="ts">
import { nextTick, onMounted, ref, useTemplateRef } from "vue";

import FormField from "../shared/components/FormField.vue";
import { useAnonymousForm } from "../shared/composables/useAnonymousForm";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { postJson } from "../shared/http";
import type { RegisterConfirmBootstrap } from "./types";

const props = defineProps<{
  bootstrap: RegisterConfirmBootstrap;
}>();

// `email` comes only to the browser that registered, which may also correct it.
const { page, isLoading, loadError, isSubmitting, load, submit } = useAnonymousForm<{ username: string; email?: string }>(
  props.bootstrap.apiUrl,
  props.bootstrap.csrfToken,
);
const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();

const query = `?${new URLSearchParams({ username: new URLSearchParams(window.location.search).get("username") ?? "" })}`;
const error = ref("");
const isChanging = ref(false);
const newAddress = ref("");
const addressErrors = ref<string[]>([]);
const addressInput = useTemplateRef<HTMLInputElement>("addressInput");

onMounted(() => load(query));

async function onResend(): Promise<void> {
  error.value = "";
  const result = await submit(query);
  if (result.ok) {
    // The server flashed the answer; the reloaded page shows it.
    window.location.reload();
  } else {
    error.value = page.value!.form.nonFieldErrors.join(" ");
  }
}

async function startChange(): Promise<void> {
  newAddress.value = page.value!.email!;
  addressErrors.value = [];
  isChanging.value = true;
  await nextTick();
  addressInput.value?.select();
}

async function onChange(event: Event): Promise<void> {
  if (!validateForm(event.target as HTMLFormElement)) {
    return;
  }
  error.value = "";
  // Cleared first, so a repeated refusal marks the field again.
  addressErrors.value = [];
  isSubmitting.value = true;
  const result = await postJson(
    `${props.bootstrap.addressApiUrl}${query}`,
    { email: newAddress.value },
    undefined,
    "POST",
    { "X-CSRFToken": props.bootstrap.csrfToken },
  );
  isSubmitting.value = false;
  if (result.ok) {
    window.location.reload();
    return;
  }
  addressErrors.value = result.errors.email ?? [];
  error.value = [...(result.errors.__all__ ?? []), result.error].filter(Boolean).join(" ");
}
</script>

<template>
  <div data-register-confirm-shell>
    <div class="row justify-content-center">
      <div class="col-md-8 col-lg-7">
        <div class="card card-primary">
          <div v-if="isLoading" class="card-body text-muted">Loading email validation details...</div>
          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger" role="alert">{{ loadError }}</div>
          </div>
          <div v-else-if="page" class="card-body">
            <small class="text-muted d-block pb-1">Step 2 of 3: Verify your email</small>
            <template v-if="page.email">
              <p>We created the account <strong>{{ page.username }}</strong> and sent a link to</p>
              <p>
                <strong class="text-break me-3">{{ page.email }}</strong>
                <button v-if="!isChanging" type="button" class="btn btn-link p-0 align-baseline" @click="startChange">Change address</button>
              </p>
              <form v-if="isChanging" class="mb-3" novalidate @submit.prevent="onChange" @focusout="onFieldBlur" @input="onFieldInput">
                <FormField input-id="id_email" label="Email address" required :errors="addressErrors">
                  <input
                    id="id_email"
                    ref="addressInput"
                    v-model="newAddress"
                    type="email"
                    name="email"
                    class="form-control"
                    :class="{ 'is-invalid': addressErrors.length }"
                    autocomplete="email"
                    required
                  >
                </FormField>
                <button type="submit" class="btn btn-primary me-2" :disabled="isSubmitting">Send the link there</button>
                <button type="button" class="btn btn-link" @click="isChanging = false">Cancel</button>
              </form>
              <p>Open the link to go on. It can take a few minutes; check your spam folder too.</p>
            </template>
            <template v-else>
              <p>We created the account for <strong>{{ page.username }}</strong>.</p>
              <p>
                Before you can log in, your email address needs to be validated.
                Please check your inbox and click on the link to proceed.
              </p>
              <p class="text-muted">If you can't find the email in a couple minutes, check your spam folder. If it's not there, you can ask for another email below.</p>
            </template>

            <div v-if="error" class="alert alert-danger" role="alert">{{ error }}</div>
            <button type="button" class="btn mt-3" :class="page.email ? 'btn-outline-secondary' : 'btn-secondary'" :title="page.email ? undefined : 'Resend verification email'" :disabled="isSubmitting" @click="onResend">
              {{ page.email ? "Send it again" : "Resend email" }}
            </button>
          </div>
          <div class="card-footer d-flex justify-content-between">
            <a :href="bootstrap.loginUrl" class="btn btn-link" title="Return to login">Back to login</a>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
