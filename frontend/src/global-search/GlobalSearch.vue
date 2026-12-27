<script setup lang="ts">
// The navbar search box: a dropdown of matching users, groups and organizations as you type;
// submitting goes to the full user search page.
import { onBeforeUnmount, onMounted, ref } from "vue";

import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { getJson } from "../shared/http";
import { groupDetailUrl, organizationDetailUrl, userProfileUrl } from "../shared/urlTemplates";
import type { GlobalSearchBootstrap, GlobalSearchPayload } from "./types";

const props = defineProps<{
  bootstrap: GlobalSearchBootstrap;
}>();

const DEBOUNCE_MS = 180;

const query = ref("");
const results = ref<GlobalSearchPayload | null>(null);
const open = ref(false);
const form = ref<HTMLFormElement | null>(null);
const input = ref<HTMLInputElement | null>(null);
const { isLoading, run } = useLatestRequest();
let debounceTimer: number | undefined;

// Below Bootstrap's md the box is too narrow for the full hint; its accessible name keeps it.
const narrowScreen = window.matchMedia("(max-width: 767.98px)");
const isNarrow = ref(narrowScreen.matches);

function onWidthChange(event: MediaQueryListEvent): void {
  isNarrow.value = event.matches;
}

function hide(): void {
  open.value = false;
}

async function search(term: string): Promise<void> {
  open.value = true;
  const answered = await run(
    () => getJson<GlobalSearchPayload>(`${props.bootstrap.apiUrl}?q=${encodeURIComponent(term)}`),
    (payload) => {
      // The box may have been emptied or edited while the answer was on its way.
      if (query.value.trim() === term) {
        results.value = payload;
      }
    },
    "",
  );
  if (!answered) {
    hide();
  }
}

function onInput(): void {
  window.clearTimeout(debounceTimer);
  const term = query.value.trim();
  if (!term) {
    hide();
    return;
  }
  debounceTimer = window.setTimeout(() => void search(term), DEBOUNCE_MS);
}

function onFocus(): void {
  const term = query.value.trim();
  if (term) {
    void search(term);
  }
}

function onDocumentClick(event: MouseEvent): void {
  if (open.value && !form.value?.contains(event.target as Node)) {
    hide();
  }
}

function onDocumentKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape") {
    hide();
    input.value?.blur();
  }
}

onMounted(() => {
  document.addEventListener("click", onDocumentClick);
  document.addEventListener("keydown", onDocumentKeydown);
  narrowScreen.addEventListener("change", onWidthChange);
});
onBeforeUnmount(() => {
  narrowScreen.removeEventListener("change", onWidthChange);
  window.clearTimeout(debounceTimer);
  document.removeEventListener("click", onDocumentClick);
  document.removeEventListener("keydown", onDocumentKeydown);
});
</script>

<template>
  <form
    ref="form"
    class="d-flex w-100 justify-content-center position-relative"
    :action="bootstrap.usersUrl"
    method="get"
    role="search"
    aria-label="Search"
  >
    <div class="input-group input-group-sm">
      <input
        id="global-search-input"
        ref="input"
        v-model="query"
        class="form-control alx-navbar-search-input"
        type="search"
        name="q"
        :placeholder="isNarrow ? 'Search' : bootstrap.hasDirectoryAccess ? 'Search users, groups and organizations...' : 'Search groups...'"
        :aria-label="bootstrap.hasDirectoryAccess ? 'Search users, groups and organizations' : 'Search groups'"
        autocomplete="off"
        spellcheck="false"
        @input="onInput"
        @focus="onFocus"
      >
      <button class="btn alx-navbar-search-btn" type="submit" aria-label="Search" title="Search the directory">
        <i class="fas fa-search" />
      </button>
    </div>

    <div
      id="global-search-menu"
      class="dropdown-menu dropdown-menu-lg"
      :class="{ show: open }"
      data-alx-follow-theme
      style="top: 100%;"
      aria-label="Search results"
    >
      <template v-if="bootstrap.hasDirectoryAccess">
        <h6 class="dropdown-header">Users</h6>
        <div v-if="isLoading || !results" class="dropdown-item text-muted"><i class="fas fa-circle-notch fa-spin me-2" />Searching…</div>
        <div v-else-if="!results.users?.length" class="dropdown-item text-muted">No users found</div>
        <template v-else>
          <a v-for="user in results.users" :key="user.username" class="dropdown-item" :href="userProfileUrl(user.username)">
            <div class="fw-bold search-result-line">{{ user.username }}</div>
            <div v-if="user.full_name" class="text-muted small search-result-line">{{ user.full_name }}</div>
          </a>
        </template>
        <div class="dropdown-divider" />
      </template>

      <h6 class="dropdown-header">Groups</h6>
      <div v-if="isLoading || !results" class="dropdown-item text-muted"><i class="fas fa-circle-notch fa-spin me-2" />Searching…</div>
      <div v-else-if="!results.groups.length" class="dropdown-item text-muted">No groups found</div>
      <template v-else>
        <a v-for="group in results.groups" :key="group.cn" class="dropdown-item" :href="groupDetailUrl(group.cn)">
          <div class="fw-bold search-result-line">{{ group.cn }}</div>
          <div v-if="group.description" class="text-muted small search-result-line">{{ group.description }}</div>
        </a>
      </template>

      <template v-if="bootstrap.hasDirectoryAccess">
        <div class="dropdown-divider" />
        <h6 class="dropdown-header">Organizations</h6>
        <div v-if="isLoading || !results" class="dropdown-item text-muted"><i class="fas fa-circle-notch fa-spin me-2" />Searching…</div>
        <div v-else-if="!results.orgs?.length" class="dropdown-item text-muted">No organizations found</div>
        <template v-else>
          <a v-for="org in results.orgs" :key="org.id" class="dropdown-item" :href="organizationDetailUrl(org.id)">
            <div class="fw-bold search-result-line">{{ org.name }}</div>
          </a>
        </template>
      </template>
    </div>
  </form>
</template>

<style scoped>
/* Keeps long names inside the results box. */
.search-result-line {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
