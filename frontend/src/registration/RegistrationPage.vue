<script setup lang="ts">
import { computed, onMounted } from "vue";

import FormField from "../shared/components/FormField.vue";
import { useAnonymousForm } from "../shared/composables/useAnonymousForm";
import { useFormValidation } from "../shared/composables/useFormValidation";
import type { ServerFormField } from "../shared/serverForm";
import type { RegisterPageBootstrap } from "./types";

const props = defineProps<{
  bootstrap: RegisterPageBootstrap;
}>();

const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();
const { page, isLoading, loadError, isSubmitting, load, submit } = useAnonymousForm<{ registration_open: boolean }>(
  props.bootstrap.apiUrl,
  props.bootstrap.csrfToken,
);

// An account invitation link lands here with ?invite=; it must survive the trip through the login tab.
const inviteQuery = new URLSearchParams(window.location.search).get("invite");
const query = inviteQuery ? `?${new URLSearchParams({ invite: inviteQuery })}` : "";
const loginUrl = `${props.bootstrap.loginUrl}${query}`;
const registerUrl = `${props.bootstrap.registerUrl}${query}`;

const visibleFields = computed(() => page.value?.form.fields.filter((field) => field.widget !== "hidden") ?? []);
const nameFields = computed(() => visibleFields.value.filter((field) => field.name === "first_name" || field.name === "last_name"));

const fieldLabels: Record<string, string> = {
  username: "Username",
  first_name: "First name",
  last_name: "Last name",
  email: "Email address",
  over_16: "I am over 16 years old",
};

function fieldLabel(field: ServerFormField): string {
  return fieldLabels[field.name] || field.name;
}

onMounted(() => load(query));

async function onSubmit(event: Event): Promise<void> {
  if (!validateForm(event.target as HTMLFormElement)) {
    return;
  }
  const result = await submit<{ username: string }>();
  if (result.ok) {
    window.location.assign(`${props.bootstrap.confirmUrl}?${new URLSearchParams({ username: result.data!.username })}`);
  }
}
</script>

<template>
  <div data-register-shell>
    <div class="row align-items-start public-auth-layout">
      <div class="col-lg-7 public-auth-hero">
        <h1 class="public-auth-title">AlmaLinux Accounts</h1>
        <p class="public-auth-lead d-none d-lg-block">
          AlmaLinux Accounts provides the ability to create and manage your account across AlmaLinux's entire infrastructure.
        </p>
      </div>

      <div class="col-12 col-lg-5">
        <div class="card card-primary card-tabs public-auth-card">
          <div class="card-header p-0 pt-1">
            <ul class="nav nav-tabs">
              <li class="nav-item">
                <a class="nav-link" :href="loginUrl">Login</a>
              </li>
              <li class="nav-item">
                <a class="nav-link active" :href="registerUrl">Register</a>
              </li>
            </ul>
          </div>

          <div v-if="isLoading" class="card-body text-muted">Loading registration form...</div>

          <div v-else-if="loadError" class="card-body">
            <div class="alert alert-danger mb-0" role="alert">{{ loadError }}</div>
          </div>

          <template v-else-if="page && !page.registration_open">
            <div class="card-body">
              <div class="alert alert-info">Registration is closed at the moment.</div>
              <a class="btn btn-outline-primary" :href="bootstrap.loginUrl" title="Return to login">Back to login</a>
            </div>
          </template>

          <template v-else-if="page">
            <small class="text-muted d-block px-3 pt-2 pb-1">Step 1 of 3: Account details</small>
            <form novalidate @submit.prevent="onSubmit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
              <div class="card-body">
                <div v-if="page.form.nonFieldErrors.length" class="alert alert-danger" role="alert">
                  <div v-for="errorItem in page.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div>
                </div>

                <template v-for="field in visibleFields" :key="field.name">
                  <FormField v-if="field.widget === 'checkbox'" :field="field" :label="fieldLabel(field)" check>
                    <input
                      :id="field.id"
                      v-model="field.checked"
                      type="checkbox"
                      :name="field.name"
                      value="on"
                      class="form-check-input"
                      :class="{ 'is-invalid': field.errors.length }"
                      :required="field.required"
                      :disabled="field.disabled"
                      v-bind="field.attrs"
                    >
                  </FormField>

                  <!-- First and last name share a row, rendered where the first name comes. -->
                  <div v-else-if="field.name === 'first_name'" class="row gx-2">
                    <FormField v-for="nameField in nameFields" :key="nameField.name" class="col-md-6" :field="nameField" :label="fieldLabel(nameField)">
                      <input
                        :id="nameField.id"
                        v-model="nameField.value"
                        :type="nameField.widget"
                        :name="nameField.name"
                        class="form-control"
                        :class="{ 'is-invalid': nameField.errors.length }"
                        :required="nameField.required"
                        :disabled="nameField.disabled"
                        v-bind="nameField.attrs"
                      >
                    </FormField>
                  </div>

                  <FormField v-else-if="field.name !== 'last_name'" :field="field" :label="fieldLabel(field)">
                    <input
                      :id="field.id"
                      v-model="field.value"
                      :type="field.widget"
                      :name="field.name"
                      class="form-control"
                      :class="{ 'is-invalid': field.errors.length }"
                      :required="field.required"
                      :disabled="field.disabled"
                      v-bind="field.attrs"
                    >
                    <template v-if="field.name === 'username'" #help>
                      Lowercase letters (a-z), digits (0-9), and hyphens only. 5-32 characters. Example: <code>alice-smith42</code>
                    </template>
                  </FormField>
                </template>
              </div>

              <div class="card-footer d-flex justify-content-end">
                <button type="submit" class="btn btn-primary" title="Create your account" :disabled="isSubmitting">Register</button>
              </div>
            </form>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>