<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";

import SearchInput from "../shared/components/SearchInput.vue";
import WidgetGrid from "../shared/components/WidgetGrid.vue";
import WidgetOrganization from "../shared/components/WidgetOrganization.vue";
import { useRoutedList } from "../shared/composables/useRoutedList";
import { readPageParam } from "../shared/routeQuery";
import { organizationDetailUrl, organizationEditUrl } from "../shared/urlTemplates";
import type { OrganizationCardItem, OrganizationsBootstrap, OrganizationsCardPayload, OrganizationsResponse } from "./types";

const props = defineProps<{
  bootstrap: OrganizationsBootstrap;
}>();

type OrganizationsCard = "sponsor" | "mirror";

// Undefined until the API says whether the viewer has one, so the creation notice can't flash by.
const myOrganization = ref<OrganizationCardItem | null | undefined>(undefined);
const sponsorCard = ref<OrganizationsCardPayload | null>(null);
const mirrorCard = ref<OrganizationsCardPayload | null>(null);
const canManageMemberships = ref(false);
const sponsorQ = ref("");
const mirrorQ = ref("");
const sponsorPage = ref(1);
const mirrorPage = ref(1);
// Cards with a reload in flight. Every request sends both cards' state, so the newest answer
// is also current for the cards of the requests it superseded.
const pendingCards = reactive(new Set<OrganizationsCard>());
const { isLoading, error, routeUrl, load } = useRoutedList<OrganizationsResponse>({
  apiUrl: props.bootstrap.apiUrl,
  routeValues: () => ({
    q_sponsor: sponsorQ.value,
    q_mirror: mirrorQ.value,
    page_sponsor: sponsorPage.value,
    page_mirror: mirrorPage.value,
  }),
  applyRoute: (params) => {
    // `q` and `page` are the sponsor card's parameters from before the page had two cards.
    sponsorQ.value = params.get("q_sponsor") || params.get("q") || "";
    mirrorQ.value = params.get("q_mirror") || "";
    sponsorPage.value = readPageParam(params, params.get("page_sponsor") ? "page_sponsor" : "page");
    mirrorPage.value = readPageParam(params, "page_mirror");
    // Both cards' state came from the URL.
    pendingCards.add("sponsor");
    pendingCards.add("mirror");
  },
  onPayload: (payload) => {
    canManageMemberships.value = payload.can_manage_memberships;
    myOrganization.value = payload.my_organization;
    // Only reloaded cards take the answer's search term, so text typed into the other
    // card's search box survives.
    if (pendingCards.has("sponsor")) {
      sponsorCard.value = payload.sponsor_card;
      sponsorQ.value = payload.sponsor_card.q;
    }
    if (pendingCards.has("mirror")) {
      mirrorCard.value = payload.mirror_card;
      mirrorQ.value = payload.mirror_card.q;
    }
  },
  errorMessage: "Unable to load organizations right now.",
});
const isSponsorLoading = computed(() => isLoading.value && pendingCards.has("sponsor"));
const isMirrorLoading = computed(() => isLoading.value && pendingCards.has("mirror"));

// Loading stops only once the newest request settled (useLatestRequest), so nothing is pending then.
watch(isLoading, (loading) => {
  if (!loading) {
    pendingCards.clear();
  }
});

async function loadCard(card: OrganizationsCard): Promise<void> {
  pendingCards.add(card);
  await load(true);
}

function buildPageHref(card: OrganizationsCard, pageNumber: number): string {
  return routeUrl(card === "sponsor" ? { page_sponsor: pageNumber } : { page_mirror: pageNumber });
}

async function onSponsorPageChange(pageNumber: number): Promise<void> {
  sponsorPage.value = pageNumber;
  await loadCard("sponsor");
}

async function onMirrorPageChange(pageNumber: number): Promise<void> {
  mirrorPage.value = pageNumber;
  await loadCard("mirror");
}

async function onSponsorSearch(): Promise<void> {
  sponsorPage.value = 1;
  await loadCard("sponsor");
}

async function onMirrorSearch(): Promise<void> {
  mirrorPage.value = 1;
  await loadCard("mirror");
}
</script>

<template>
  <div data-organizations-vue-root>
    <div v-if="myOrganization !== undefined || isLoading" class="card">
      <div class="card-header">
        <h3 class="card-title mb-0">My organization</h3>
      </div>
      <div class="card-body">
        <span v-if="myOrganization === undefined" class="spinner-border spinner-border-sm text-muted" role="status" aria-label="Loading" />
        <!-- The viewer is its representative, whom the edit page always admits. -->
        <WidgetOrganization
          v-else-if="myOrganization"
          plain
          :name="myOrganization.name"
          :status="myOrganization.status"
          :detail-url="organizationDetailUrl(myOrganization.id)"
          :logo-url="myOrganization.logo_url"
          :link-to-detail="myOrganization.link_to_detail"
          :memberships="myOrganization.memberships"
        >
          <div class="small text-muted mt-1">You are its representative</div>
          <template #action>
            <a :href="organizationEditUrl(myOrganization.id)" class="btn btn-sm btn-outline-primary">Edit details</a>
          </template>
        </WidgetOrganization>
        <template v-else>
          <div class="alert alert-info">
            Create an organization profile only if you are an employee or authorized representative of the organization applying to sponsor AlmaLinux.
          </div>
          <a :href="bootstrap.createUrl" class="btn btn-primary" title="Create a new organization">Create organization</a>
        </template>
      </div>
    </div>

    <div v-if="error" class="text-muted mb-3">{{ error }}</div>

    <div class="card">
      <div class="card-header">
        <div class="d-flex align-items-center justify-content-between" style="gap: .75rem;">
          <h3 class="card-title mb-0">AlmaLinux Sponsor Members</h3>
          <SearchInput
            v-model="sponsorQ"
            name="q_sponsor"
            label="Search sponsor organizations"
            submit-title="Search sponsor organizations"
            @submit="onSponsorSearch"
          />
        </div>
      </div>
      <div class="card-body">
        <WidgetGrid
          :items="sponsorCard?.items || []"
          :is-loading="isSponsorLoading"
          :error="''"
          empty-message="No AlmaLinux sponsor members found."
          :pagination="sponsorCard?.pagination || null"
          :build-page-href="(pageNumber) => buildPageHref('sponsor', pageNumber)"
          @page-change="onSponsorPageChange"
        >
          <template #item="{ item }">
            <WidgetOrganization
              :name="(item as OrganizationCardItem).name"
              :status="(item as OrganizationCardItem).status"
              :detail-url="organizationDetailUrl((item as OrganizationCardItem).id)"
              :logo-url="(item as OrganizationCardItem).logo_url"
              :link-to-detail="(item as OrganizationCardItem).link_to_detail"
              :memberships="(item as OrganizationCardItem).memberships"
            />
          </template>
        </WidgetGrid>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <div class="d-flex align-items-center justify-content-between" style="gap: .75rem;">
          <h3 class="card-title mb-0">Mirror Sponsor Members</h3>
          <SearchInput
            v-model="mirrorQ"
            name="q_mirror"
            label="Search mirror organizations"
            submit-title="Search mirror organizations"
            @submit="onMirrorSearch"
          />
        </div>
      </div>
      <div class="card-body">
        <WidgetGrid
          :items="mirrorCard?.items || []"
          :is-loading="isMirrorLoading"
          :error="''"
          :empty-message="
            canManageMemberships
              ? 'No mirror sponsor members or organizations without memberships found.'
              : 'No mirror sponsor members found.'
          "
          :pagination="mirrorCard?.pagination || null"
          :build-page-href="(pageNumber) => buildPageHref('mirror', pageNumber)"
          @page-change="onMirrorPageChange"
        >
          <template #item="{ item }">
            <WidgetOrganization
              :name="(item as OrganizationCardItem).name"
              :status="(item as OrganizationCardItem).status"
              :detail-url="organizationDetailUrl((item as OrganizationCardItem).id)"
              :logo-url="(item as OrganizationCardItem).logo_url"
              :link-to-detail="(item as OrganizationCardItem).link_to_detail"
              :memberships="(item as OrganizationCardItem).memberships"
            />
          </template>
        </WidgetGrid>
      </div>
    </div>
  </div>
</template>
