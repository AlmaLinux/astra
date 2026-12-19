<script setup lang="ts">
import { computed } from "vue";

import { formatMembershipTimestamp } from "../../shared/dateFormatting";
import type { ContactedEmail } from "../types";

const props = defineProps<{
  modalId: string;
  contactedEmail: ContactedEmail;
}>();

// post_office's RecipientDeliveryStatus codes.
const RECIPIENT_DELIVERY_STATUS_LABELS: Record<number, string> = {
  10: "Accepted",
  20: "Delivered",
  30: "Opened",
  40: "Clicked",
  50: "Deferred",
  60: "Soft Bounced",
  65: "Undetermined Bounced",
  70: "Hard Bounced",
  80: "Spam Complaint",
  90: "Unsubscribed",
};
// post_office's Log statuses: sent/failed plus the recipient delivery codes.
const LOG_STATUS_LABELS: Record<number, string> = { 0: "sent", 1: "failed", ...RECIPIENT_DELIVERY_STATUS_LABELS };

const deliverySummary = computed(() => {
  const status = props.contactedEmail.recipient_delivery_status;
  if (status === null) {
    return "No aggregate recipient status recorded.";
  }
  return RECIPIENT_DELIVERY_STATUS_LABELS[status] ?? String(status);
});
const recipientCount = computed(
  () => props.contactedEmail.to.length + props.contactedEmail.cc.length + props.contactedEmail.bcc.length,
);

function logStatusLabel(status: number): string {
  return LOG_STATUS_LABELS[status] ?? String(status);
}
</script>

<template>
  <div class="modal fade" :id="modalId" tabindex="-1" role="dialog" aria-hidden="true" :aria-labelledby="`${modalId}-title`">
    <div class="modal-dialog modal-lg" role="document">
      <div class="modal-content">
        <div class="modal-header">
          <h5 class="modal-title" :id="`${modalId}-title`">Email details</h5>
          <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close" title="Close email details"></button>
        </div>
        <div class="modal-body">
          <dl class="row mb-0">
            <dt class="col-sm-3">To</dt>
            <dd class="col-sm-9">{{ (contactedEmail.to || []).join(', ') }}</dd>
            <dt class="col-sm-3">Subject</dt>
            <dd class="col-sm-9">{{ contactedEmail.subject || '' }}</dd>
            <template v-if="contactedEmail.from_email">
              <dt class="col-sm-3">From</dt>
              <dd class="col-sm-9">{{ contactedEmail.from_email }}</dd>
            </template>
            <template v-if="(contactedEmail.cc || []).length">
              <dt class="col-sm-3">CC</dt>
              <dd class="col-sm-9">{{ (contactedEmail.cc || []).join(', ') }}</dd>
            </template>
            <template v-if="(contactedEmail.bcc || []).length">
              <dt class="col-sm-3">BCC</dt>
              <dd class="col-sm-9">{{ (contactedEmail.bcc || []).join(', ') }}</dd>
            </template>
            <template v-if="contactedEmail.reply_to">
              <dt class="col-sm-3">Reply-To</dt>
              <dd class="col-sm-9">{{ contactedEmail.reply_to }}</dd>
            </template>
            <dt class="col-sm-3">Recipient delivery summary</dt>
            <dd class="col-sm-9">
              {{ deliverySummary }}
              <div v-if="recipientCount > 1" class="text-muted small">
                Single rolled-up status across all recipients. Individual recipient outcomes may differ.
              </div>
            </dd>
          </dl>
          <div v-if="contactedEmail.headers.length" class="mt-3">
            <div class="text-muted small mb-1">Other headers</div>
            <ul class="small mb-0">
              <li v-for="header in contactedEmail.headers" :key="header.join(':')">
                <strong>{{ header[0] }}:</strong> {{ header[1] }}
              </li>
            </ul>
          </div>
          <hr>
          <h6 class="text-muted">HTML</h6>
          <!-- Emails are shown as recipients see them, on white, in either theme. -->
          <iframe
            v-if="contactedEmail.html"
            :srcdoc="contactedEmail.html"
            sandbox=""
            title="Email HTML preview"
            style="width: 100%; height: 320px; border: 1px solid var(--bs-border-color); border-radius: .25rem; background: #fff;"
          ></iframe>
          <div v-else class="border rounded p-2 bg-body-tertiary text-body-secondary small">No HTML content.</div>
          <h6 class="text-muted mt-3">Plain text</h6>
          <pre class="border rounded p-2 bg-body-tertiary text-body mb-0" style="max-height: 260px; overflow: auto; white-space: pre-wrap;">{{ contactedEmail.text || '' }}</pre>
          <hr>
          <h6 class="text-muted">Delivery logs</h6>
          <table v-if="contactedEmail.logs.length" class="table table-sm">
            <thead>
              <tr>
                <th style="width: 30%;">Time</th>
                <th style="width: 20%;">Status</th>
                <th>Message</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="log in contactedEmail.logs" :key="`${log.date}-${log.status}-${log.message}`">
                <td>{{ formatMembershipTimestamp(log.date) }}</td>
                <td>{{ logStatusLabel(log.status) }}</td>
                <td>
                  {{ log.message }}
                  <div v-if="log.exception_type" class="text-muted small">{{ log.exception_type }}</div>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-else class="text-muted small">No delivery logs recorded.</div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-secondary" data-bs-dismiss="modal" title="Close email details">Close</button>
        </div>
      </div>
    </div>
  </div>
</template>