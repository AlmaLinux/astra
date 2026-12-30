<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import ConfirmModal from "../shared/components/ConfirmModal.vue";
import ExternalLink from "../shared/components/ExternalLink.vue";
import MembershipCard from "../shared/components/MembershipCard.vue";
import MembershipEntryItem, {
  type MembershipEntryManagement,
  type MembershipTypeData,
} from "../shared/components/MembershipEntryItem.vue";
import MembershipPendingItem from "../shared/components/MembershipPendingItem.vue";
import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { countryDisplayName } from "../shared/countryName";
import { getJson } from "../shared/http";
import { formatUtcDate } from "../shared/dateFormatting";
import { formatUsd, membershipRequestActionUrl, pendingMembershipBadge } from "../shared/membershipPresentation";
import { fillUrlTemplate, membershipRequestDetailUrl, organizationInvoiceUrl, userProfileUrl } from "../shared/urlTemplates";
import type {
  OrganizationDetailBootstrap,
  OrganizationDetailContactGroup,
  OrganizationDetailMembership,
  OrganizationDetailPendingMembership,
  OrganizationDetailResponse,
} from "./types";

const props = defineProps<{
  bootstrap: OrganizationDetailBootstrap;
}>();

const payload = ref<OrganizationDetailResponse | null>(null);
const { isLoading, error, run } = useLatestRequest();
const activeContactKey = ref("representative");
// The membership whose invoice dialog is open.
const invoiceMembershipKey = ref<string | null>(null);
const actionMessage = ref("");

const CONTACT_LABELS: Record<string, string> = {
  business: "Business",
  marketing: "PR and marketing",
  technical: "Technical",
};

const visibleContactGroup = computed<OrganizationDetailContactGroup | null>(() => {
  if (!payload.value) {
    return null;
  }
  return payload.value.organization.contact_groups.find((group) => group.key === activeContactKey.value) || null;
});

const membershipNotes = computed(() => {
  if (!payload.value || !props.bootstrap.membershipNotes) {
    return null;
  }

  return {
    ...props.bootstrap.membershipNotes,
    targetType: "org",
    target: String(payload.value.organization.id),
  };
});

function addressLines(): string[] {
  if (!payload.value) {
    return [];
  }

  const address = payload.value.organization.address;
  const lines: string[] = [];
  if (address.street) {
    lines.push(address.street);
  }

  const cityLine = [address.city, address.state, address.postal_code].filter(Boolean).join(address.city && address.state ? ", " : " ").trim();
  if (cityLine) {
    lines.push(cityLine);
  }
  if (address.country_code) {
    lines.push(countryDisplayName(address.country_code));
  }
  return lines;
}

// The template is empty for viewers who cannot use Send Mail.
function sendMailUrl(email: string): string {
  if (!props.bootstrap.sendMailUrlTemplate) {
    return `mailto:${email}`;
  }
  return fillUrlTemplate(props.bootstrap.sendMailUrlTemplate, "__email__", email);
}

function renewalUrl(membership: OrganizationDetailMembership): string {
  if (!membership.can_renew) {
    return "";
  }
  return membershipRequestActionUrl(props.bootstrap.membershipRequestUrl, membership.renewal_membership_type_code);
}

function tierChangeUrl(membership: OrganizationDetailMembership): string {
  if (!membership.can_request_tier_change) {
    return "";
  }
  return membershipRequestActionUrl(props.bootstrap.membershipRequestUrl, membership.tier_change_membership_type_code);
}

function management(membership: OrganizationDetailMembership): MembershipEntryManagement | null {
  if (!membership.can_manage) {
    return null;
  }
  return {
    modalId: `sponsorship-expiry-modal-${membership.membership_type.code}`,
    targetName: organizationName(),
    targetNoun: "organization name",
    duesUsd: membership.dues_usd,
    updateUrl: fillUrlTemplate(props.bootstrap.membershipUpdateUrlTemplate, "__membership_id__", membership.id),
    terminateUrl: fillUrlTemplate(props.bootstrap.membershipTerminateUrlTemplate, "__membership_id__", membership.id),
  };
}

// The requests that would renew or change a held membership are shown with it.
function replacingRequests(membership: OrganizationDetailMembership): OrganizationDetailPendingMembership[] {
  return (payload.value?.organization.pending_memberships ?? []).filter(
    (request) => request.replaces_membership_type_code === membership.membership_type.code,
  );
}

const newRequests = computed(() => {
  const heldCodes = new Set(payload.value?.organization.memberships.map((membership) => membership.membership_type.code));
  return (payload.value?.organization.pending_memberships ?? []).filter(
    (request) => !heldCodes.has(request.replaces_membership_type_code ?? ""),
  );
});

function isRenewal(request: OrganizationDetailPendingMembership): boolean {
  return request.membership_type.code === request.replaces_membership_type_code;
}

// What the request costs, following its number.
function requestDuesText({ dues }: OrganizationDetailPendingMembership): string {
  if (!dues) {
    return "";
  }
  if (dues.current_usd === null) {
    return `, ${formatUsd(dues.default_usd)}`;
  }
  const kept = dues.current_usd === 0 ? "the dues waived" : `the ${formatUsd(dues.current_usd)} dues`;
  return `, keeps ${kept} if the committee confirms the agreement`;
}

function requestBadge(request: OrganizationDetailPendingMembership): { label: string; className: string } {
  return pendingMembershipBadge(request.status, Boolean(payload.value?.organization.is_representative));
}

// The page's only statement of a paid tier's dues: descriptions are shown without them.
// First requests have no dues yet (null), so they show the standard price.
function duesLabel(membershipType: MembershipTypeData, dues: number | null): string {
  const defaultDues = membershipType.annual_dues_usd;
  if (!(defaultDues > 0)) {
    return "";
  }
  if (dues === null || dues >= defaultDues) {
    return `Annual dues: ${formatUsd(defaultDues)}`;
  }
  if (dues === 0) {
    return "In-kind sponsor: dues waived";
  }
  return `Annual dues: ${formatUsd(dues)} (discounted from ${formatUsd(defaultDues)})`;
}

function invoiceModalId(membership: OrganizationDetailMembership): string {
  return `sponsorship-invoice-modal-${membership.membership_type.code}`;
}

function invoiceActionLabel(membership: OrganizationDetailMembership): string {
  return membership.invoice?.available ? "Regenerate invoice" : "Generate invoice";
}

function invoiceRegenerateActionUrl(membership: OrganizationDetailMembership): string {
  return fillUrlTemplate(props.bootstrap.sponsorshipInvoiceRegenerateUrlTemplate, "__membership_type_code__", membership.membership_type.code);
}

function organizationName(): string {
  return payload.value?.organization.name || "";
}

function contactLabel(key: string): string {
  return CONTACT_LABELS[key] || key;
}

async function load(): Promise<void> {
  await run(
    () => getJson<OrganizationDetailResponse>(props.bootstrap.apiUrl),
    (data) => {
      payload.value = data;
    },
    "Unable to load organization details right now.",
  );
}

async function onMembershipChanged(message: string): Promise<void> {
  actionMessage.value = message;
  await load();
}

function openInvoiceDialog(membership: OrganizationDetailMembership): void {
  invoiceMembershipKey.value = membership.key;
}

async function onInvoiceRegenerated(): Promise<void> {
  invoiceMembershipKey.value = null;
  actionMessage.value = "Invoice generated.";
  await load();
}

onMounted(async () => {
  await load();
});
</script>

<template>
  <div data-organization-detail-vue-root>
    <div v-if="error" class="text-muted mb-3">{{ error }}</div>
    <div v-else-if="isLoading && !payload" class="text-muted mb-3">Loading organization details...</div>
    <template v-else-if="payload">
      <div v-if="actionMessage" class="alert alert-success mb-3" role="status" data-test="organization-action-message">{{ actionMessage }}</div>
      <div class="card organization-hero">
        <div v-if="payload.organization.status === 'unclaimed'" class="ribbon-wrapper ribbon-lg">
          <div class="ribbon text-bg-warning">Unclaimed</div>
        </div>
        <div class="card-body">
          <div class="d-flex align-items-start flex-wrap" style="gap: 1rem;">
            <div class="d-flex align-items-center" style="gap: 1rem;">
              <div class="organization-hero-logo">
                <img v-if="payload.organization.logo_url" :src="payload.organization.logo_url" :alt="payload.organization.name">
                <div v-else class="organization-hero-logo--placeholder" aria-hidden="true">
                  <i class="fas fa-building" />
                </div>
              </div>

              <div>
                <div class="h4 mb-1">{{ payload.organization.name }}</div>
                <div v-if="payload.organization.website" class="text-muted small">
                  <ExternalLink :url="payload.organization.website" />
                </div>
              </div>
            </div>
          </div>

        </div>
      </div>

      <div class="row">
        <div class="col-12">
          <div class="card card-primary card-outline card-outline-tabs">
            <div class="card-header p-0 border-bottom-0">
              <ul class="nav nav-tabs">
                <li class="pt-2 px-3"><h3 class="card-title">Contacts</h3></li>
                <li class="nav-item">
                  <button type="button" class="nav-link" :class="{ active: activeContactKey === 'representative' }" :aria-pressed="activeContactKey === 'representative'" @click="activeContactKey = 'representative'">Representative</button>
                </li>
                <li v-for="group in payload.organization.contact_groups" :key="group.key" class="nav-item">
                  <button type="button" class="nav-link" :class="{ active: activeContactKey === group.key }" :aria-pressed="activeContactKey === group.key" @click="activeContactKey = group.key">{{ contactLabel(group.key) }}</button>
                </li>
              </ul>
            </div>

            <div class="card-body">
              <template v-if="activeContactKey === 'representative'">
                <dl class="row mb-0">
                  <dt class="col-sm-4">Name</dt>
                  <dd class="col-sm-8">{{ payload.organization.representative.full_name || 'Not provided.' }}</dd>
                  <dt class="col-sm-4">Username</dt>
                  <dd class="col-sm-8">
                    <a v-if="payload.organization.representative.username" :href="userProfileUrl(payload.organization.representative.username)">{{ payload.organization.representative.username }}</a>
                    <template v-else>Not provided.</template>
                  </dd>
                </dl>
                <p v-if="payload.organization.is_representative" class="small text-muted mt-2 mb-0" data-representative-note>
                  You vote and sign for this organization. To hand this over to a colleague,
                  <a :href="`mailto:${bootstrap.membershipCommitteeEmail}`">write to the Membership Committee</a>
                  with their username.
                </p>
              </template>

              <dl v-else-if="visibleContactGroup" class="row mb-0">
                <dt class="col-sm-4">Name</dt>
                <dd class="col-sm-8">{{ visibleContactGroup.name || 'Not provided.' }}</dd>
                <dt class="col-sm-4">Email</dt>
                <dd class="col-sm-8">
                  <a v-if="visibleContactGroup.email" :href="sendMailUrl(visibleContactGroup.email)">{{ visibleContactGroup.email }}</a>
                  <template v-else>Not provided.</template>
                </dd>
                <dt class="col-sm-4">Phone</dt>
                <dd class="col-sm-8">{{ visibleContactGroup.phone || 'Not provided.' }}</dd>
              </dl>
            </div>
          </div>
        </div>
      </div>

      <div class="row">
        <div class="col-12">
          <div class="card organization-info-card">
            <div class="card-header">
              <h3 class="card-title mb-0">
                <i class="fas fa-info-circle me-1 text-muted" />
                Organization information
              </h3>
            </div>

            <div class="card-body">
              <div class="row">
                <div class="col-12 col-lg-6 mb-3 mb-lg-0">
                  <div class="p-3 bg-body-tertiary rounded border h-100">
                    <div class="d-flex align-items-center mb-3">
                      <i class="fas fa-link text-muted me-2" />
                      <div class="h6 mb-0 fw-bold">Website</div>
                    </div>

                    <div v-if="payload.organization.website" class="small">
                      <ExternalLink :url="payload.organization.website" />
                    </div>
                    <div v-else class="text-muted">Not provided.</div>
                  </div>
                </div>

                <div class="col-12 col-lg-6">
                  <div class="p-3 bg-body-tertiary rounded border h-100">
                    <div class="d-flex align-items-center mb-3">
                      <i class="fas fa-map-marker-alt text-muted me-2" />
                      <div class="h6 mb-0 fw-bold">Address</div>
                    </div>

                    <address v-if="addressLines().length" class="mb-0">
                      <div v-for="line in addressLines()" :key="line">{{ line }}</div>
                    </address>
                    <div v-else class="text-muted">No address provided.</div>

                    <div v-if="payload.organization.billing_notes" class="mt-3">
                      <div class="small fw-bold text-muted">Billing notes</div>
                      <div style="white-space: pre-line;">{{ payload.organization.billing_notes }}</div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="row">
        <div class="col-12">
          <MembershipCard
            :notes="membershipNotes"
          >
            <template #actions>
              <a
                v-if="payload.organization.can_view_history"
                :href="bootstrap.membershipHistoryUrl"
                class="btn btn-sm btn-outline-secondary"
                title="View membership history"
              >History</a>
              <a
                v-if="payload.organization.can_request_membership && payload.organization.can_request_any"
                :href="bootstrap.membershipRequestUrl"
                class="btn btn-sm btn-outline-primary"
                title="Request membership"
              >Request membership</a>
            </template>

            <template v-for="membership in payload.organization.memberships" :key="membership.key">
            <MembershipEntryItem
              :class="{ 'border-bottom-0': replacingRequests(membership).length }"
              :membership-type="membership.membership_type"
              :description="membership.membership_type.description"
              :created-at="membership.created_at"
              :expires-at="membership.expires_at"
              :is-expiring-soon="membership.is_expiring_soon"
              :expires-label="formatUtcDate(membership.expires_at)"
              :management="management(membership)"
              @membership-changed="onMembershipChanged"
            >
              <template #details>
                <div v-if="duesLabel(membership.membership_type, membership.dues_usd)" class="small" :data-membership-dues="membership.membership_type.code">
                  <i class="fas fa-hand-holding-dollar me-1" />{{ duesLabel(membership.membership_type, membership.dues_usd) }}
                </div>
                <div v-if="membership.invoice?.available && membership.invoice.organization_id !== null" class="small">
                  <a
                    :href="organizationInvoiceUrl(membership.invoice.organization_id, membership.invoice.number)"
                    target="_blank"
                    rel="noopener"
                    title="Download the invoice (PDF)"
                  ><i class="fas fa-file-pdf me-1" />Download invoice {{ membership.invoice.number }}</a>
                </div>
              </template>

              <template #actions="{ openManagement }">
                <div class="d-flex flex-column align-items-end" style="gap: .5rem;">
                  <div
                    v-if="renewalUrl(membership) || tierChangeUrl(membership) || membership.invoice"
                    class="d-flex align-items-center justify-content-end flex-wrap"
                    style="gap: .5rem;"
                    data-membership-actions="representative"
                  >
                    <a
                      v-if="renewalUrl(membership)"
                      :href="renewalUrl(membership)"
                      class="btn btn-sm btn-primary"
                      title="Request renewal for this membership"
                    >Request renewal</a>
                    <a
                      v-if="tierChangeUrl(membership)"
                      :href="tierChangeUrl(membership)"
                      class="btn btn-sm btn-outline-primary"
                      title="Request a change of tier"
                    >Change tier</a>
                    <button
                      v-if="membership.invoice"
                      type="button"
                      class="btn btn-sm btn-outline-secondary"
                      data-invoice-action="open"
                      title="Rebuild the renewal invoice from the current organization details"
                      @click="openInvoiceDialog(membership)"
                    >{{ invoiceActionLabel(membership) }}</button>
                  </div>

                  <div
                    v-if="management(membership)"
                    class="d-flex align-items-center justify-content-end flex-wrap"
                    style="gap: .5rem;"
                    data-membership-actions="committee"
                  >
                    <button
                      type="button"
                      class="btn btn-sm btn-outline-secondary"
                      title="Edit or terminate this membership"
                      @click="openManagement"
                    >Edit membership</button>
                  </div>
                </div>
              </template>

              <ConfirmModal
                v-if="membership.invoice && invoiceMembershipKey === membership.key"
                :id="invoiceModalId(membership)"
                :title="`${invoiceActionLabel(membership)}: ${membership.membership_type.name} for ${organizationName()}`"
                :confirm-label="invoiceActionLabel(membership)"
                confirm-title="Generate the invoice now"
                confirm-class="btn-primary"
                confirm-test-id="confirm-invoice"
                :action-url="invoiceRegenerateActionUrl(membership)"
                @done="onInvoiceRegenerated"
                @close="invoiceMembershipKey = null"
              >
                The invoice will be rebuilt from the organization's current name, address and billing notes.
                Its download link stays the same.
              </ConfirmModal>
            </MembershipEntryItem>

            <li v-if="replacingRequests(membership).length" class="list-group-item pt-0">
              <div
                v-for="request in replacingRequests(membership)"
                :key="request.key"
                class="border rounded p-3 d-flex justify-content-between align-items-start flex-wrap"
                style="gap: .5rem;"
                :data-membership-request="request.request_id"
              >
                <div style="min-width: 0; flex: 1 1 12rem;">
                  <div class="fw-bold">{{ isRenewal(request) ? "Renewal for another year" : `Change to ${request.membership_type.name}` }}</div>
                  <div class="small text-muted">
                    <a :href="membershipRequestDetailUrl(request.request_id)">Request #{{ request.request_id }}</a>{{ requestDuesText(request) }}
                  </div>
                </div>
                <a :href="membershipRequestDetailUrl(request.request_id)" :class="requestBadge(request).className">{{ requestBadge(request).label }}</a>
              </div>
            </li>
            </template>

            <MembershipPendingItem
              v-for="pendingMembership in newRequests"
              :key="pendingMembership.key"
              :entry="pendingMembership"
              :description="pendingMembership.membership_type.description"
              :request-url="membershipRequestDetailUrl(pendingMembership.request_id)"
              :is-owner="Boolean(payload.organization.is_representative)"
            >
              <template #details>
                <div v-if="duesLabel(pendingMembership.membership_type, null)" class="small">
                  <i class="fas fa-hand-holding-dollar me-1" />{{ duesLabel(pendingMembership.membership_type, null) }}
                </div>
              </template>
            </MembershipPendingItem>

            <li v-if="!payload.organization.memberships.length && !payload.organization.pending_memberships.length" class="list-group-item text-muted">
              No membership selected
            </li>
          </MembershipCard>
        </div>
      </div>
    </template>
  </div>
</template>
