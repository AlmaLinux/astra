<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import FormProblemLine from "../shared/components/FormProblemLine.vue";
import ListEditor from "../shared/components/ListEditor.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { applyFieldErrors, getJson, postJson } from "../shared/http";
import type { GroupFormBootstrap, GroupFormGetResponse } from "./types";

const props = defineProps<{
  bootstrap: GroupFormBootstrap;
}>();

const { validateForm, showRefusal, problem, onFieldBlur, onFieldInput } = useFormValidation();
const isLoading = ref(false);
const isSubmitting = ref(false);
const loadError = ref("");
const submitError = ref("");
const fields = reactive(
  ["description", "fas_url", "fas_mailing_list", "fas_discussion_url", "fas_irc_channels"].map(
    (name) => ({ name, errors: [] as string[] }),
  ),
);
const fieldErrors = computed(() => Object.fromEntries(fields.map((field) => [field.name, field.errors])));

const formState = reactive({
  cn: "",
  description: "",
  fas_url: "",
  fas_mailing_list: "",
  fas_discussion_url: "",
  fas_irc_channels: "",
});

function applyPayload(payload: GroupFormGetResponse): void {
  formState.cn = payload.group.cn;
  formState.description = payload.group.description;
  formState.fas_url = payload.group.fas_url;
  formState.fas_mailing_list = payload.group.fas_mailing_list;
  formState.fas_discussion_url = payload.group.fas_discussion_url;
  formState.fas_irc_channels = payload.group.fas_irc_channels.join("\n");
}

async function loadForm(): Promise<void> {
  isLoading.value = true;
  loadError.value = "";

  try {
    applyPayload(await getJson<GroupFormGetResponse>(props.bootstrap.apiUrl));
  } catch {
    loadError.value = "Unable to load group editor right now.";
  } finally {
    isLoading.value = false;
  }
}

async function submit(event: Event): Promise<void> {
  const form = event.target as HTMLFormElement;
  if (!validateForm(form)) {
    return;
  }
  isSubmitting.value = true;
  submitError.value = "";
  // Cleared first, so a field refused again is marked again (see useFormValidation).
  applyFieldErrors(fields, {});

  const result = await postJson(
    props.bootstrap.apiUrl,
    {
      description: formState.description,
      fas_url: formState.fas_url,
      fas_mailing_list: formState.fas_mailing_list,
      fas_discussion_url: formState.fas_discussion_url,
      fas_irc_channels: formState.fas_irc_channels,
    },
    "Unable to save group info right now.",
    "PUT",
  );
  isSubmitting.value = false;
  if (!result.ok) {
    const formWide = applyFieldErrors(fields, result.errors);
    // A field's refusal is said under the field and by the button; only the rest goes in the alert.
    submitError.value = [result.error, ...formWide].filter(Boolean).join(" ");
    await showRefusal(form);
    return;
  }

  window.location.assign(props.bootstrap.detailUrl);
}

onMounted(loadForm);
</script>

<template>
  <div data-group-form-vue-root>
    <div v-if="loadError" class="alert alert-danger">{{ loadError }}</div>
    <div v-else-if="isLoading" class="text-muted">Loading group editor...</div>
    <div v-else class="row">
      <div class="col-lg-8">
        <div class="card card-outline card-primary">
          <div class="card-header">
            <h3 class="card-title">Group info</h3>
          </div>

          <form novalidate @submit.prevent="submit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
            <div class="card-body">
              <FormField label="Description" input-id="group-description" :errors="fieldErrors.description">
                <textarea id="group-description" v-model="formState.description" name="description" rows="3" class="form-control" :class="{ 'is-invalid': fieldErrors.description?.length }" />
              </FormField>

              <FormField label="URL" input-id="group-fas-url" :errors="fieldErrors.fas_url">
                <input id="group-fas-url" v-model="formState.fas_url" name="fas_url" type="url" class="form-control" :class="{ 'is-invalid': fieldErrors.fas_url?.length }">
              </FormField>

              <FormField label="Mailing list" input-id="group-mailing-list" :errors="fieldErrors.fas_mailing_list">
                <input id="group-mailing-list" v-model="formState.fas_mailing_list" name="fas_mailing_list" type="email" class="form-control" :class="{ 'is-invalid': fieldErrors.fas_mailing_list?.length }">
              </FormField>

              <FormField label="Discussion URL" input-id="group-discussion-url" :errors="fieldErrors.fas_discussion_url">
                <input id="group-discussion-url" v-model="formState.fas_discussion_url" name="fas_discussion_url" type="url" class="form-control" :class="{ 'is-invalid': fieldErrors.fas_discussion_url?.length }">
              </FormField>

              <div class="mb-0">
                <div class="form-label">Chat channels</div>
                <div class="help mb-2">
                  Chat channels:
                  <ul class="mb-0">
                    <li>Mattermost: <strong>~channel</strong> or <strong>~channel:server.name:team</strong> (default <strong>{{ props.bootstrap.chatDefaults.mattermostServer }}</strong>, team <strong>{{ props.bootstrap.chatDefaults.mattermostTeam }}</strong>)</li>
                    <li>IRC: <strong>#channel</strong> or <strong>#channel:server.name</strong> (default <strong>{{ props.bootstrap.chatDefaults.ircServer }}</strong>)</li>
                    <li>Matrix: <strong>matrix:/#channel</strong> or <strong>matrix://server.name/#channel</strong> (default <strong>{{ props.bootstrap.chatDefaults.matrixServer }}</strong>)</li>
                  </ul>
                </div>
                <ListEditor
                  v-model="formState.fas_irc_channels"
                  label="Chat channel"
                  add-label="Add channel"
                  add-title="Add another chat channel"
                  :chat="{ kind: 'channel', defaults: props.bootstrap.chatDefaults }"
                />
                <div v-for="errorItem in fieldErrors.fas_irc_channels || []" :key="errorItem" data-chat-channels-error class="invalid-feedback d-block mt-2">{{ errorItem }}</div>
              </div>

              <div v-if="submitError" class="mt-3 alert alert-danger">{{ submitError }}</div>
            </div>

            <div class="card-footer d-flex justify-content-end align-items-center flex-wrap" style="gap: .5rem;">
              <FormProblemLine :problem="problem" prefix="Not saved yet" />
              <a class="btn btn-outline-secondary" :href="props.bootstrap.detailUrl">Cancel</a>
              <button type="submit" class="btn btn-primary" :disabled="isSubmitting">
                <i class="fas fa-save me-1" />
                Save
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>
