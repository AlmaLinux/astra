<script setup lang="ts">
import FormField from "../shared/components/FormField.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import type { RegisterPageBootstrap, RegistrationFormField } from "./types";

const props = defineProps<{
  bootstrap: RegisterPageBootstrap;
}>();

const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();

// The form posts natively; stop only an invalid submit.
function onSubmit(event: Event): void {
  if (!validateForm(event.target as HTMLFormElement)) {
    event.preventDefault();
  }
}

const payload = props.bootstrap.payload;
const hiddenFields = payload.form.fields.filter((field) => field.widget === "hidden");
const visibleFields = payload.form.fields.filter((field) => field.widget !== "hidden");
const nameFields = visibleFields.filter((field) => field.name === "first_name" || field.name === "last_name");

const fieldLabels: Record<string, string> = {
  username: "Username",
  first_name: "First name",
  last_name: "Last name",
  email: "Email address",
  over_16: "I am over 16 years old",
};

function fieldLabel(field: RegistrationFormField): string {
  return fieldLabels[field.name] || field.name;
}
</script>

<template>
  <div data-register-shell>
    <div class="row align-items-start public-auth-layout">
      <div class="col-lg-7 d-none d-lg-block">
        <h1 class="public-auth-title">AlmaLinux Accounts</h1>
        <p class="public-auth-lead">
          AlmaLinux Accounts provides the ability to create and manage your account across AlmaLinux's entire infrastructure.
        </p>
      </div>

      <div class="col-12 col-lg-5">
        <div class="card card-primary card-tabs public-auth-card">
          <div class="card-header p-0 pt-1">
            <ul class="nav nav-tabs" role="tablist">
              <li class="nav-item">
                <a class="nav-link" :href="bootstrap.loginUrl">Login</a>
              </li>
              <li class="nav-item">
                <a class="nav-link active" :href="bootstrap.registerUrl">Register</a>
              </li>
            </ul>
          </div>

          <template v-if="!payload.registrationOpen">
            <div class="card-body">
              <div class="alert alert-info">Registration is closed at the moment.</div>
              <a class="btn btn-outline-primary" :href="bootstrap.loginUrl" title="Return to login">Back to login</a>
            </div>
          </template>

          <template v-else>
            <small class="text-muted d-block px-3 pt-2 pb-1">Step 1 of 3: Account details</small>
            <form
              :action="bootstrap.submitUrl"
              method="post"
              novalidate
              @submit="onSubmit"
              @focusout="onFieldBlur"
              @input="onFieldInput"
              @change="onFieldInput"
            >
              <input type="hidden" name="csrfmiddlewaretoken" :value="bootstrap.csrfToken || ''">
              <input
                v-for="field in hiddenFields"
                :key="field.name"
                type="hidden"
                :name="field.name"
                :id="field.id"
                :value="field.value"
              >

              <div class="card-body">
                <div v-if="payload.form.nonFieldErrors.length" class="alert alert-danger" role="alert">
                  <div v-for="errorItem in payload.form.nonFieldErrors" :key="errorItem">{{ errorItem }}</div>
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
                <button type="submit" class="btn btn-primary" title="Create your account">Register</button>
              </div>
            </form>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>