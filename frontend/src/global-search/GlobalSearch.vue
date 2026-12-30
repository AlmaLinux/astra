<script setup lang="ts">
// The navbar search box, an ARIA combobox: a list of matching users, groups and organizations as
// you type. Enter and the search button open the marked result, the first one by default. Those
// who may browse the directory get a last row that opens the full users list.
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from "vue";

import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { getJson } from "../shared/http";
import { navigate } from "../shared/leaving";
import { groupDetailUrl, organizationDetailUrl, userProfileUrl } from "../shared/urlTemplates";
import type { GlobalSearchBootstrap, GlobalSearchPayload } from "./types";

const props = defineProps<{
  bootstrap: GlobalSearchBootstrap;
}>();

const DEBOUNCE_MS = 180;

interface SearchResult {
  href: string;
  title: string;
  detail: string;
}

const query = ref("");
const term = computed(() => query.value.trim());
const results = shallowRef<{ term: string; payload: GlobalSearchPayload } | null>(null);
const open = ref(false);
// Index of the marked option, counted through the whole list; -1 marks none.
const marked = ref(-1);
const form = ref<HTMLFormElement | null>(null);
const input = ref<HTMLInputElement | null>(null);
const { run } = useLatestRequest();
let debounceTimer: number | undefined;
// The text Enter was used on before its results were in; "" when none is waiting.
let awaitedTerm = "";

// Never the results of earlier text: null until the current text's are in.
const found = computed(() => (results.value?.term === term.value ? results.value.payload : null));

const view = computed(() => {
  const payload = found.value;
  const directory = props.bootstrap.hasDirectoryAccess;
  const groups = {
    noun: "groups",
    heading: "Groups",
    items: (payload?.groups ?? []).map((group): SearchResult => ({ href: groupDetailUrl(group.cn), title: group.cn, detail: group.description })),
  };
  const sections = !directory ? [groups] : [
    {
      noun: "users",
      heading: "Users",
      items: (payload?.users ?? []).map((user): SearchResult => ({ href: userProfileUrl(user.username), title: user.username, detail: user.full_name })),
    },
    groups,
    {
      noun: "organizations",
      heading: "Organizations",
      items: (payload?.orgs ?? []).map((org): SearchResult => ({ href: organizationDetailUrl(org.id), title: org.name, detail: "" })),
    },
  ];
  const hrefs: string[] = [];
  const numbered = sections.map((section) => ({
    ...section,
    items: section.items.map((item) => ({ ...item, index: hrefs.push(item.href) - 1 })),
  }));
  const matches = hrefs.length;
  const allUsers = payload && directory
    ? { index: matches, href: `${props.bootstrap.usersUrl}?q=${encodeURIComponent(term.value)}` }
    : null;
  if (allUsers) {
    hrefs.push(allUsers.href);
  }
  return {
    hrefs,
    matches,
    allUsers,
    // With nothing found, one line says so in place of the empty sections.
    sections: payload && !matches ? [] : numbered,
    nothingFound: payload && !matches ? `No ${directory ? "users, groups or organizations" : "groups"} match '${term.value}'.` : "",
  };
});

function optionId(index: number): string {
  return `global-search-option-${index}`;
}

const activeDescendant = computed(() => (open.value && view.value.hrefs[marked.value] ? optionId(marked.value) : undefined));

// Below Bootstrap's md the box is too narrow for the full hint; its accessible name keeps it.
const narrowScreen = window.matchMedia("(max-width: 767.98px)");
const isNarrow = ref(narrowScreen.matches);

function onWidthChange(event: MediaQueryListEvent): void {
  isNarrow.value = event.matches;
}

function hide(): void {
  // Or the pause in typing ends later and opens the list again.
  window.clearTimeout(debounceTimer);
  debounceTimer = undefined;
  open.value = false;
  awaitedTerm = "";
}

function onFocusOut(event: FocusEvent): void {
  if (!form.value?.contains(event.relatedTarget as Node | null)) {
    hide();
  }
}

function openMarked(): void {
  const href = view.value.hrefs[marked.value];
  if (href) {
    navigate(href);
  }
}

async function search(searched: string): Promise<void> {
  window.clearTimeout(debounceTimer);
  debounceTimer = undefined;
  open.value = true;
  const answered = await run(
    () => getJson<GlobalSearchPayload>(`${props.bootstrap.apiUrl}?q=${encodeURIComponent(searched)}`),
    (payload) => {
      // The box may have been emptied or edited while the answer was on its way.
      if (term.value !== searched) {
        return;
      }
      results.value = { term: searched, payload };
      marked.value = view.value.matches ? 0 : -1;
      if (awaitedTerm === searched) {
        awaitedTerm = "";
        openMarked();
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
  debounceTimer = undefined;
  awaitedTerm = "";
  const typed = term.value;
  if (!typed) {
    hide();
    return;
  }
  open.value = true;
  debounceTimer = window.setTimeout(() => void search(typed), DEBOUNCE_MS);
}

// Enter in the box and the search button.
function onSubmit(): void {
  if (!term.value) {
    input.value?.focus();
  } else if (!open.value) {
    // Nothing is marked on a closed list: show it first.
    void search(term.value);
  } else if (found.value) {
    openMarked();
  } else {
    awaitedTerm = term.value;
    // Otherwise the request is already on its way.
    if (debounceTimer !== undefined) {
      void search(term.value);
    }
  }
}

async function onArrow(step: 1 | -1): Promise<void> {
  if (!term.value) {
    return;
  }
  if (!open.value) {
    await search(term.value);
    return;
  }
  const count = view.value.hrefs.length;
  if (!count) {
    return;
  }
  const from = marked.value < 0 && step < 0 ? 0 : marked.value;
  marked.value = (from + step + count) % count;
  await nextTick();
  // jsdom has no scrollIntoView.
  document.getElementById(optionId(marked.value))?.scrollIntoView?.({ block: "nearest" });
}

function onFocus(event: FocusEvent): void {
  // Coming back from one of the results changes nothing.
  if (term.value && !form.value?.contains(event.relatedTarget as Node | null)) {
    void search(term.value);
  }
}

function onDocumentClick(event: MouseEvent): void {
  if (open.value && !form.value?.contains(event.target as Node)) {
    hide();
  }
}

function onDocumentKeydown(event: KeyboardEvent): void {
  if (event.key !== "Escape" || !open.value) {
    return;
  }
  // Or the browser empties the search box as well.
  event.preventDefault();
  // A focused result is about to disappear.
  if (form.value?.contains(document.activeElement)) {
    input.value?.focus();
  }
  hide();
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
    role="search"
    aria-label="Search"
    @submit.prevent="onSubmit"
    @focusout="onFocusOut"
  >
    <div class="input-group input-group-sm">
      <input
        id="global-search-input"
        ref="input"
        v-model="query"
        class="form-control alx-navbar-search-input"
        type="search"
        role="combobox"
        aria-autocomplete="list"
        aria-controls="global-search-listbox"
        :aria-expanded="open"
        :aria-activedescendant="activeDescendant"
        :placeholder="isNarrow ? 'Search' : bootstrap.hasDirectoryAccess ? 'Search users, groups and organizations...' : 'Search groups...'"
        :aria-label="bootstrap.hasDirectoryAccess ? 'Search users, groups and organizations' : 'Search groups'"
        autocomplete="off"
        spellcheck="false"
        @input="onInput"
        @focus="onFocus"
        @keydown.down.exact.prevent="onArrow(1)"
        @keydown.up.exact.prevent="onArrow(-1)"
      >
      <button class="btn alx-navbar-search-btn" type="submit" aria-label="Search" title="Search the directory">
        <i class="fas fa-search" />
      </button>
    </div>

    <!-- Pressing on a result must not take the focus first: Safari gives links none, which would close the list. -->
    <div
      id="global-search-menu"
      class="dropdown-menu dropdown-menu-lg"
      :class="{ show: open }"
      data-alx-follow-theme
      style="top: 100%;"
      @mousedown.prevent
    >
      <div role="status">
        <div v-if="view.nothingFound" class="dropdown-item-text text-muted text-break">{{ view.nothingFound }}</div>
      </div>
      <div id="global-search-listbox" role="listbox" aria-label="Search results">
        <div
          v-for="(section, position) in view.sections"
          :key="section.noun"
          role="group"
          :aria-labelledby="`global-search-${section.noun}`"
        >
          <div v-if="position" class="dropdown-divider" />
          <!-- Not a heading, which a listbox may not hold; the group takes its name from it. -->
          <div :id="`global-search-${section.noun}`" role="presentation" class="dropdown-header text-body-secondary text-start">{{ section.heading }}</div>
          <div v-if="!found" class="dropdown-item-text text-muted"><i class="fas fa-circle-notch fa-spin me-2" />Searching…</div>
          <div v-else-if="!section.items.length" class="dropdown-item-text text-muted text-break">No {{ section.noun }} match '{{ term }}'.</div>
          <a
            v-for="item in section.items"
            :id="optionId(item.index)"
            :key="item.href"
            class="dropdown-item"
            :class="{ active: item.index === marked }"
            role="option"
            :aria-selected="item.index === marked"
            :href="item.href"
            @focus="marked = item.index"
            @mousemove="marked = item.index"
          >
            <div class="fw-bold search-result-line">{{ item.title }}</div>
            <div v-if="item.detail" class="small search-result-line" :class="{ 'text-muted': item.index !== marked }">{{ item.detail }}</div>
          </a>
        </div>
        <template v-if="view.allUsers">
          <div class="dropdown-divider" role="presentation" />
          <a
            :id="optionId(view.allUsers.index)"
            class="dropdown-item search-result-line"
            :class="{ active: view.allUsers.index === marked }"
            role="option"
            :aria-selected="view.allUsers.index === marked"
            :href="view.allUsers.href"
            @focus="marked = view.allUsers.index"
            @mousemove="marked = view.allUsers.index"
          >All users matching '{{ term }}'</a>
        </template>
      </div>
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
