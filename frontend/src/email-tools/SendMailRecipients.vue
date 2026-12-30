<script setup lang="ts">
// Who the send goes to, who was left out of it, and the list to check before sending.
import { computed, ref } from "vue";

import PaginationNav from "../shared/components/PaginationNav.vue";
import { plural } from "../shared/plural";
import type { DuplicateAddress, LeftOutRecipient, SendMailRecipientPreview } from "./types";

const PAGE_SIZE = 25;
// A long list of bad rows is for the file to fix; the first few say what is wrong with it.
const NAMED_LIMIT = 10;

const props = defineProps<{
  preview: SendMailRecipientPreview;
  loading: boolean;
}>();

const shown = ref(false);
const query = ref("");
const page = ref(1);

function leftOutName(entry: LeftOutRecipient): string {
  const address = entry.address ? `'${entry.address}'` : "no email address";
  if (entry.username !== null) {
    return `${entry.username} (${address})`;
  }
  // A typed address has neither a person nor a row to name it by.
  if (entry.row === null) {
    return address;
  }
  return `${entry.address ? address : "no address"} (row ${entry.row})`;
}

function duplicateName(duplicate: DuplicateAddress): string {
  return `${duplicate.address} (${duplicate.rows.length ? `rows ${duplicate.rows.join(", ")}` : `${duplicate.count} times`})`;
}

function named<T>(entries: T[], name: (entry: T) => string): string {
  const more = entries.length - NAMED_LIMIT;
  return entries.slice(0, NAMED_LIMIT).map(name).join(", ") + (more > 0 ? ` and ${more} more` : "");
}

const leftOut = computed(() => {
  const entries = props.preview.leftOut;
  if (!entries.length) {
    return "";
  }
  const first = entries[0]!;
  let unit = plural(entries.length, "row");
  if (first.row === null) {
    unit = first.username === null ? plural(entries.length, "address", "addresses") : plural(entries.length, "person", "people");
  }
  return `${entries.length} ${unit} left out: ${named(entries, leftOutName)}.`;
});

const duplicates = computed(() => (
  props.preview.duplicates.length
    ? `Listed twice or more, and ${plural(props.preview.duplicates.length, "gets", "get")} an email for each: ${named(props.preview.duplicates, duplicateName)}.`
    : ""
));

const matches = computed(() => {
  const needle = query.value.trim().toLowerCase();
  return needle
    ? props.preview.recipients.filter((recipient) => (
      [recipient.name, recipient.email, recipient.username].some((value) => value.toLowerCase().includes(needle))
    ))
    : props.preview.recipients;
});
const numPages = computed(() => Math.ceil(matches.value.length / PAGE_SIZE));
// A new load or search can have fewer pages than the one being read.
const currentPage = computed(() => Math.min(page.value, Math.max(numPages.value, 1)));
const rows = computed(() => matches.value.slice((currentPage.value - 1) * PAGE_SIZE, currentPage.value * PAGE_SIZE));

function search(event: Event): void {
  query.value = (event.target as HTMLInputElement).value;
  page.value = 1;
}
</script>

<template>
  <div class="alert alert-info mb-2">
    <strong>
      <span id="send-mail-recipient-count">
        <span v-if="loading" class="spinner-border spinner-border-sm" style="vertical-align: middle;" role="status"><span class="visually-hidden">Loading...</span></span>
        <template v-else>{{ preview.recipientCount }}</template>
      </span>
    </strong>
    {{ plural(preview.recipientCount, "recipient") }}.
    <span v-if="leftOut" class="text-break">{{ leftOut }}</span>
    <div v-if="duplicates" class="text-break">{{ duplicates }}</div>
  </div>
  <template v-if="preview.recipients.length">
    <button type="button" class="btn btn-link p-0 mb-2" :aria-expanded="shown" @click="shown = !shown">
      {{ shown ? "Hide recipients" : "Show recipients" }}
    </button>
    <div v-if="shown" class="mb-3" data-send-mail-recipient-list>
      <input
        type="search"
        class="form-control form-control-sm mb-2"
        placeholder="Search"
        aria-label="Search recipients"
        :value="query"
        @input="search"
        @keydown.enter.prevent
      >
      <div class="table-responsive">
        <table class="table table-sm table-striped mb-2">
          <thead>
            <tr><th>Name</th><th>Email</th></tr>
          </thead>
          <tbody>
            <tr v-for="(recipient, index) in rows" :key="index">
              <td class="text-break">{{ recipient.name || recipient.username }}</td>
              <td class="text-break">{{ recipient.email }}</td>
            </tr>
            <tr v-if="!rows.length"><td colspan="2" class="text-muted">No recipient matches.</td></tr>
          </tbody>
        </table>
      </div>
      <PaginationNav
        :pagination="{ count: matches.length, page: currentPage, num_pages: numPages, page_size: PAGE_SIZE }"
        :build-page-href="() => '#'"
        aria-label="Recipient pages"
        @page-change="page = $event"
      />
    </div>
  </template>
</template>
