<script setup lang="ts">
import { ref } from "vue";

import SearchInput from "../shared/components/SearchInput.vue";
import WidgetGrid from "../shared/components/WidgetGrid.vue";
import WidgetUser from "../shared/components/WidgetUser.vue";
import { useRoutedList } from "../shared/composables/useRoutedList";
import type { PaginationPayload } from "../shared/pagination";
import { readPageParam } from "../shared/routeQuery";
import type { UserSummaryWithAvatar } from "../shared/types";
import type { UsersBootstrap, UsersGridResponse } from "./types";

const props = defineProps<{
  bootstrap: UsersBootstrap;
}>();

const items = ref<UserSummaryWithAvatar[]>([]);
const pagination = ref<PaginationPayload | null>(null);
const q = ref("");
const currentPage = ref(1);
const { isLoading, error, routeUrl, load } = useRoutedList<UsersGridResponse>({
  apiUrl: props.bootstrap.usersApiUrl,
  routeValues: () => ({ q: q.value.trim(), page: currentPage.value }),
  applyRoute: (params) => {
    q.value = params.get("q") || "";
    currentPage.value = readPageParam(params);
  },
  onPayload: (payload) => {
    items.value = payload.users;
    pagination.value = payload.pagination;
    currentPage.value = payload.pagination.page;
  },
  errorMessage: "Unable to load users right now.",
});

function pageHref(page: number): string {
  return routeUrl({ page });
}

function asItem(item: unknown): UserSummaryWithAvatar {
  return item as UserSummaryWithAvatar;
}

async function onPageChange(pageNumber: number): Promise<void> {
  currentPage.value = pageNumber;
  await load(true);
}

async function submitSearch(): Promise<void> {
  currentPage.value = 1;
  await load(true);
}
</script>

<template>
  <div class="card" data-users-vue-root>
    <div class="card-header">
      <div class="card-tools">
        <SearchInput
          v-model="q"
          name="q"
          placeholder="Search users..."
          label="Search users"
          submit-title="Search users"
          @submit="submitSearch"
        />
      </div>
    </div>

    <div class="card-body">
      <WidgetGrid
        :items="items"
        :is-loading="isLoading"
        :error="error"
        empty-message="No users found."
        :pagination="pagination"
        :build-page-href="pageHref"
        @page-change="onPageChange"
      >
        <template #item="{ item }">
          <WidgetUser
            :username="asItem(item).username"
            :full-name="asItem(item).full_name"
            :avatar-url="asItem(item).avatar_url"
          />
        </template>
      </WidgetGrid>
    </div>
  </div>
</template>
