<script setup lang="ts">
import { computed, ref } from "vue";

import ConfirmModal from "../shared/components/ConfirmModal.vue";
import FormField from "../shared/components/FormField.vue";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { csvLine } from "../shared/csv";
import { downloadFile } from "../shared/download";
import { postForm } from "../shared/http";
import { plural } from "../shared/plural";
import { userProfileUrl } from "../shared/urlTemplates";
import type {
  AccountInvitationsUploadBootstrap,
  InvitationMissingColumn,
  InvitationPreview,
  InvitationPreviewRow,
  InvitationSendSummary,
} from "./types";

const props = defineProps<{
  bootstrap: AccountInvitationsUploadBootstrap;
}>();

type Alert = { kind: "success" | "info" | "danger"; text: string };

const fileInput = ref<HTMLInputElement | null>(null);
// A custom rule rather than `required`: it reads the same `files` the upload sends.
const { validateForm, onFieldBlur, onFieldInput } = useFormValidation(() => {
  fileInput.value?.setCustomValidity(fileInput.value.files?.length ? "" : "Choose a CSV file.");
});
const fileErrors = ref<string[]>([]);
const preview = ref<InvitationPreview | null>(null);
const missingColumn = ref<InvitationMissingColumn | null>(null);
const selectedTemplate = ref("");
const confirmOpen = ref(false);
const busy = ref(false);
const alerts = ref<Alert[]>([]);

const queuedCount = computed(() => (preview.value ? preview.value.counts.new + preview.value.counts.resend : 0));

const STATUS_LABELS: Record<InvitationPreviewRow["status"], string> = {
  new: "New invite",
  resend: "Resend",
  existing: "Already exists",
  invalid: "Invalid",
  duplicate: "Duplicate",
};

const REASON_LABELS: Record<InvitationPreviewRow["reason"], string> = {
  "": "",
  missing_email: "Missing email",
  invalid_email: "Invalid email",
  too_long: "Email or name is too long",
  duplicate_email: "Duplicate email in upload",
  has_account: "Already has an account",
  accepted_invitation: "Accepted invitation",
};

const PUBLIC_BASE_URL_ERROR =
  "Invitation email configuration error: PUBLIC_BASE_URL must be configured to build invitation links.";

function statusLabel(row: InvitationPreviewRow): string {
  if (row.status === "existing" && row.freeipa_usernames.length > 1) {
    return "Already exists (multiple matches)";
  }
  return STATUS_LABELS[row.status];
}

function templateLabel(template: { name: string; description: string }): string {
  return template.description ? `${template.name}: ${template.description}` : template.name;
}

function summaryAlerts(summary: InvitationSendSummary): Alert[] {
  const candidates: Array<[number, Alert["kind"], string]> = [
    [summary.queued, "success", `Queued ${summary.queued} ${plural(summary.queued, "invitation")}.`],
    [summary.existing, "info", `Skipped ${summary.existing} existing ${plural(summary.existing, "account")}.`],
    [summary.skipped_org_linked, "info", `Skipped ${summary.skipped_org_linked} organization-linked invitation ${plural(summary.skipped_org_linked, "row")}.`],
    [summary.duplicate, "info", `Skipped ${summary.duplicate} duplicate ${plural(summary.duplicate, "row")}.`],
    [summary.invalid, "danger", `Skipped ${summary.invalid} invalid ${plural(summary.invalid, "row")}.`],
    [summary.config_error, "danger", PUBLIC_BASE_URL_ERROR],
    [summary.failed, "danger", `Failed to queue ${summary.failed} ${plural(summary.failed, "invitation")}.`],
  ];
  return candidates.filter(([count]) => count > 0).map(([, kind, text]) => ({ kind, text }));
}

async function upload(event: Event): Promise<void> {
  if (!validateForm(event.target as HTMLFormElement)) {
    return;
  }
  const body = new FormData();
  const file = fileInput.value?.files?.[0];
  if (file) {
    body.append("csv_file", file);
  }
  alerts.value = [];
  busy.value = true;
  // Cleared first, so a file refused again is marked again (see useFormValidation).
  fileErrors.value = [];
  const result = await postForm<InvitationPreview>(props.bootstrap.uploadApiUrl, body);
  busy.value = false;
  fileErrors.value = result.errors.csv_file ?? [];
  if (!result.ok || result.data === null) {
    const columns = (result.data as { missing_column?: InvitationMissingColumn } | null)?.missing_column;
    if (columns) {
      missingColumn.value = columns;
    } else if (result.error) {
      alerts.value = [{ kind: "danger", text: result.error }];
    }
    return;
  }
  preview.value = result.data;
  selectedTemplate.value = result.data.email_templates[0]?.name ?? "";
}

function chooseAnotherFile(): void {
  missingColumn.value = null;
  if (fileInput.value) {
    fileInput.value.value = "";
    fileInput.value.click();
  }
}

// Invented people at reserved domains, so an example sent by mistake reaches nobody.
const EXAMPLE_PEOPLE: ReadonlyArray<Record<string, string>> = [
  { email: "ada.example@example.com", full_name: "Ada Example", note: "Met at a conference" },
  { email: "sam.sample@example.org", full_name: "Sam Sample", note: "Offered to host a mirror" },
];

function downloadExample(columns: InvitationMissingColumn): void {
  const names = [...columns.required, ...columns.optional];
  const lines = [names, ...EXAMPLE_PEOPLE.map((person) => names.map((name) => person[name] ?? ""))];
  downloadFile("invitations-example.csv", `${lines.map(csvLine).join("\n")}\n`, "text/csv;charset=utf-8");
}

async function send(): Promise<void> {
  const body = new FormData();
  body.append("email_template", selectedTemplate.value);
  busy.value = true;
  const result = await postForm<InvitationSendSummary>(props.bootstrap.sendApiUrl, body);
  busy.value = false;
  confirmOpen.value = false;
  if (!result.ok || result.data === null) {
    alerts.value = [{ kind: "danger", text: result.error }];
    return;
  }
  alerts.value = summaryAlerts(result.data);
  // The server consumed the preview; the next send needs a new upload.
  preview.value = null;
}

function startOver(): void {
  preview.value = null;
  alerts.value = [];
}
</script>

<template>
  <div data-account-invitations-upload-vue-root>
    <div v-for="alert in alerts" :key="alert.text" :class="`alert alert-${alert.kind}`" :role="alert.kind === 'danger' ? 'alert' : 'status'">
      {{ alert.text }}
    </div>

    <div v-if="missingColumn" class="card">
      <div class="card-body">
        <div class="alert alert-danger text-break" role="alert">
          <strong class="d-block">This file has no "{{ missingColumn.required[0] }}" column.</strong>
          Found: {{ missingColumn.found.join(", ") }}. Needed: {{ missingColumn.required.join(", ") }}. Optional: {{ missingColumn.optional.join(", ") }}.
        </div>
        <div class="d-flex flex-wrap gap-2">
          <button type="button" class="btn btn-primary" @click="chooseAnotherFile">Choose another file</button>
          <button type="button" class="btn btn-outline-secondary" @click="downloadExample(missingColumn)">Download an example</button>
        </div>
        <p class="small text-muted mt-2 mb-0">The note is only shown to the committee.</p>
      </div>
    </div>

    <!-- Kept while the columns are explained, so "Choose another file" can open its file picker. -->
    <div v-if="preview === null" v-show="!missingColumn" class="card">
      <div class="card-body">
        <form data-test="upload-form" novalidate @submit.prevent="upload" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
          <FormField label="CSV file" input-id="id_csv_file" required :errors="fileErrors">
            <input
              id="id_csv_file"
              ref="fileInput"
              type="file"
              name="csv_file"
              accept=".csv,text/csv"
              :class="['form-control', { 'is-invalid': fileErrors.length > 0 }]"
              aria-describedby="id_csv_file_help"
            />
            <template #help><span id="id_csv_file_help">Columns: email, full_name, note.</span></template>
          </FormField>
          <button type="submit" class="btn btn-primary" title="Preview invitations before sending" :disabled="busy">
            Preview invitations
          </button>
        </form>
      </div>
    </div>

    <template v-if="preview">
      <div class="card mb-4">
        <div class="card-body">
          <div class="d-flex flex-wrap gap-3" data-test="preview-counts">
            <div class="me-2"><strong>New:</strong> {{ preview.counts.new }}</div>
            <div class="me-2"><strong>Resend:</strong> {{ preview.counts.resend }}</div>
            <div class="me-2"><strong>Existing:</strong> {{ preview.counts.existing }}</div>
            <div class="me-2"><strong>Invalid:</strong> {{ preview.counts.invalid }}</div>
            <div class="me-2"><strong>Duplicates:</strong> {{ preview.counts.duplicate }}</div>
          </div>
          <div class="d-flex flex-wrap gap-2 mt-3">
            <button
              v-if="queuedCount > 0"
              type="button"
              class="btn btn-primary"
              data-test="open-send-modal"
              title="Queue invitation emails"
              @click="confirmOpen = true"
            >Send invitations</button>
            <button
              type="button"
              class="btn btn-outline-secondary"
              data-test="upload-another"
              title="Upload another invitations CSV"
              @click="startOver"
            >Upload another CSV</button>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-body p-0">
          <table class="table table-striped mb-0">
            <thead>
              <tr>
                <th>Email</th>
                <th>Full name</th>
                <th>Note</th>
                <th>Status</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, index) in preview.rows" :key="index">
                <td>{{ row.email }}</td>
                <td>{{ row.full_name }}</td>
                <td>{{ row.note }}</td>
                <td>{{ statusLabel(row) }}</td>
                <td>
                  <span v-if="row.status === 'existing' && row.freeipa_usernames.length" class="text-muted small">
                    <template v-for="(username, usernameIndex) in row.freeipa_usernames" :key="username">
                      <a :href="userProfileUrl(username)">{{ username }}</a><span v-if="usernameIndex < row.freeipa_usernames.length - 1">, </span>
                    </template>
                  </span>
                  <span v-else-if="row.reason" class="text-muted small">{{ REASON_LABELS[row.reason] }}</span>
                </td>
              </tr>
              <tr v-if="preview.rows.length === 0">
                <td colspan="5" class="text-muted text-center py-3">No rows parsed.</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <ConfirmModal
        v-if="confirmOpen"
        id="confirm-send-modal"
        title="Confirm invitation send"
        confirm-label="Confirm and send"
        confirm-title="Confirm and send invitations"
        confirm-class="btn-primary"
        confirm-test-id="confirm-send"
        :busy="busy"
        @confirm="send"
        @close="confirmOpen = false"
      >
        <p>
          This will queue <strong>{{ queuedCount }}</strong> emails.
          Existing and invalid rows will be skipped.
        </p>
        <FormField label="Email template" input-id="id_email_template" class="mb-0">
          <select id="id_email_template" v-model="selectedTemplate" name="email_template" class="form-select">
            <option v-for="template in preview.email_templates" :key="template.name" :value="template.name">
              {{ templateLabel(template) }}
            </option>
          </select>
        </FormField>
      </ConfirmModal>
    </template>
  </div>
</template>
