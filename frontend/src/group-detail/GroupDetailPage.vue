<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";

import { buildChatLink } from "../shared/chatLinks";
import ConfirmModal from "../shared/components/ConfirmModal.vue";
import ExternalLink from "../shared/components/ExternalLink.vue";
import GuardedButton from "../shared/components/GuardedButton.vue";
import RemoteSelect from "../shared/components/RemoteSelect.vue";
import SearchInput from "../shared/components/SearchInput.vue";
import WidgetGrid from "../shared/components/WidgetGrid.vue";
import WidgetUser from "../shared/components/WidgetUser.vue";
import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { useRouteState } from "../shared/composables/useRoutedList";
import { getJson, postJson } from "../shared/http";
import { buildRouteUrl, readPageParam, routeQuery, syncHistory } from "../shared/routeQuery";
import {
  type GroupDetailBootstrap,
  type GroupMemberGroupsPayload,
  type GroupInfoResponse,
  type GroupLeadersResponse,
  type GroupMembersResponse,
  type GroupLeaderGroupItem,
  type GroupLeaderItem,
  type GroupLeaderUserItem,
  type GroupMemberItem,
  type GroupMemberGroupItem,
} from "./types";
import GroupJoinLine from "./GroupJoinLine.vue";
import { plural } from "../shared/plural";
import { groupChoices, userChoices } from "../shared/selectChoices";
import { fillUrlTemplate, groupDetailUrl } from "../shared/urlTemplates";

type MemberGridUserItem = {
  kind: "user";
  member: GroupMemberItem;
};

type MemberGridGroupItem = {
  kind: "group";
  group: GroupMemberGroupItem;
};

type MemberGridItem = MemberGridUserItem | MemberGridGroupItem;

// The actions that ask for confirmation first.
type GroupAction =
  | "leave"
  | "stop_sponsoring"
  | "remove_member"
  | "remove_member_group"
  | "promote_member"
  | "promote_member_group"
  | "demote_sponsor"
  | "demote_sponsor_group";

type GroupPostAction = GroupAction | "add_member" | "add_member_group";

// What the page says once an action is done; `name` is the user or group it affected.
const DONE_MESSAGES: Record<GroupPostAction, (name: string) => string> = {
  leave: () => "You have left the group.",
  stop_sponsoring: () => "You are no longer a Team Lead of this group.",
  add_member: (name) => `${name} was added to the group.`,
  add_member_group: (name) => `${name} was added to the group.`,
  remove_member: (name) => `${name} was removed from the group.`,
  remove_member_group: (name) => `${name} was removed from the group.`,
  promote_member: (name) => `${name} is now a Team Lead.`,
  promote_member_group: (name) => `${name} is now a Team Lead.`,
  demote_sponsor: (name) => `${name} is no longer a Team Lead.`,
  demote_sponsor_group: (name) => `${name} is no longer a Team Lead.`,
};

const props = defineProps<{
  bootstrap: GroupDetailBootstrap;
}>();

const groupInfo = ref<GroupInfoResponse["group"] | null>(null);
const leadersPayload = ref<GroupLeadersResponse["leaders"] | null>(null);
const membersPayload = ref<(GroupMembersResponse["members"] & { member_groups: GroupMemberGroupsPayload }) | null>(null);
const actionError = ref("");
const actionMessage = ref("");
// Reloads can overlap (e.g. a page change while an action's refresh is in flight); each section
// only shows its newest answer.
const { isLoading, error, run: runInfo } = useLatestRequest();
const { isLoading: leadersLoading, error: leadersError, run: runLeaders } = useLatestRequest();
const { isLoading: membersLoading, error: membersError, run: runMembers } = useLatestRequest();
const actionSubmitting = ref(false);
const q = ref("");
const currentPage = ref(1);
const leadersPage = ref(1);
const addMemberUsername = ref("");
const addMemberGroupName = ref("");
const confirmModalOpen = ref(false);
const pendingAction = ref<{ action: GroupAction | ""; username: string; groupName: string }>({
  action: "",
  username: "",
  groupName: "",
});

const membersRows = computed<GroupMemberItem[]>(() => membersPayload.value?.items || []);
const memberGroupsRows = computed<GroupMemberGroupItem[]>(() => membersPayload.value?.member_groups?.items || []);
const leaderGroupNames = computed<Set<string>>(() => new Set(
  leaderItems.value
    .filter((item) => item.kind === "group")
    .map((item) => item.cn),
));
const memberGridItems = computed<MemberGridItem[]>(() => [
  ...memberGroupsRows.value.map((group) => ({ kind: "group", group }) satisfies MemberGridGroupItem),
  ...membersRows.value.map((member) => ({ kind: "user", member }) satisfies MemberGridUserItem),
]);
const membersCount = computed(() => groupInfo.value?.member_count || 0);
const membersPagination = computed(() => membersPayload.value?.pagination || null);
const leaderItems = computed<GroupLeaderItem[]>(() => leadersPayload.value?.items || []);
const leadersPagination = computed(() => leadersPayload.value?.pagination || null);
const groupChatLinks = computed(() => (groupInfo.value?.fas_irc_channels || []).map((value) => ({
  raw: value,
  link: buildChatLink(value, { kind: "channel", config: props.bootstrap.chatConfig }),
})));

function asLeaderItem(row: unknown): GroupLeaderItem {
  return row as GroupLeaderItem;
}

function asLeaderUser(row: unknown): GroupLeaderUserItem {
  return row as GroupLeaderUserItem;
}

function asLeaderGroup(row: unknown): GroupLeaderGroupItem {
  return row as GroupLeaderGroupItem;
}

function asMemberGridItem(row: unknown): MemberGridItem {
  return row as MemberGridItem;
}

function asMemberGridUser(row: unknown): GroupMemberItem {
  return (row as MemberGridUserItem).member;
}

function asMemberGridGroup(row: unknown): GroupMemberGroupItem {
  return (row as MemberGridGroupItem).group;
}

function isLeaderGroup(item: GroupLeaderItem): item is GroupLeaderGroupItem {
  return item.kind === "group";
}

function isMemberGridGroup(item: MemberGridItem): item is MemberGridGroupItem {
  return item.kind === "group";
}

const { routeUrl } = useRouteState({
  routeValues: () => ({ q: q.value, page: currentPage.value, leaders_page: leadersPage.value }),
  applyRoute: (params) => {
    q.value = params.get("q") || "";
    currentPage.value = readPageParam(params);
    leadersPage.value = readPageParam(params, "leaders_page");
  },
  load,
});

function buildPageHref(pageNumber: number): string {
  return routeUrl({ page: pageNumber });
}

function buildLeadersPageHref(pageNumber: number): string {
  return routeUrl({ leaders_page: pageNumber });
}

function groupEditHref(groupName: string): string {
  return fillUrlTemplate(props.bootstrap.editUrlTemplate, "__group_name__", groupName);
}

function groupActionButtonStyle(index: number): Record<string, string> {
  return {
    top: ".35rem",
    right: index === 0 ? ".35rem" : `${0.35 + index * 2.25}rem`,
    zIndex: "10",
  };
}

function agreementDetailHref(agreementCn: string): string {
  return fillUrlTemplate(props.bootstrap.agreementDetailUrlTemplate, "__agreement_cn__", agreementCn);
}

function isUnsigned(username: string): boolean {
  return groupInfo.value?.unsigned_usernames.includes(username) || false;
}

function sponsorActions(username: string): Array<{
  key: string;
  ariaLabel: string;
  title: string;
  buttonClass: string;
  iconClass: string;
  disabled?: boolean;
  onClick: () => void;
}> {
  if (!groupInfo.value?.is_sponsor || username === props.bootstrap.currentUsername) {
    return [];
  }

  return [
    {
      key: `demote-${username}`,
      ariaLabel: "Remove Team Lead",
      title: "Remove Team Lead role from this user",
      buttonClass: "btn btn-outline-danger btn-sm",
      iconClass: "fas fa-person-arrow-down-to-line",
      disabled: actionSubmitting.value,
      onClick: () => openConfirmModal("demote_sponsor", username),
    },
  ];
}

function memberActions(member: GroupMemberItem): Array<{
  key: string;
  ariaLabel: string;
  title: string;
  buttonClass: string;
  iconClass: string;
  disabled?: boolean;
  onClick: () => void;
}> {
  if (!groupInfo.value?.is_sponsor) {
    return [];
  }

  const username = member.username;
  const isExistingSponsor = member.is_leader === true;

  return [
    {
      key: `remove-${username}`,
      ariaLabel: "Remove member",
      title: "Remove this member from the group",
      buttonClass: "btn btn-outline-danger btn-sm",
      iconClass: "fas fa-user-minus",
      disabled: actionSubmitting.value,
      onClick: () => openConfirmModal("remove_member", username),
    },
    ...(isExistingSponsor
      ? []
      : [
          {
            key: `promote-${username}`,
            ariaLabel: "Promote to Team Lead",
            title: "Promote this member to Team Lead",
            buttonClass: "btn btn-outline-primary btn-sm",
            iconClass: "fas fa-person-arrow-up-from-line",
            disabled: actionSubmitting.value,
            onClick: () => openConfirmModal("promote_member", username),
          },
        ]),
  ];
}

function memberGroupActions(groupName: string): Array<{
  key: string;
  ariaLabel: string;
  title: string;
  buttonClass: string;
  iconClass: string;
  disabled?: boolean;
  onClick: () => void;
}> {
  if (!groupInfo.value?.is_sponsor) {
    return [];
  }

  const isExistingSponsorGroup = leadersPayload.value !== null && leaderGroupNames.value.has(groupName);

  return [
    {
      key: `remove-member-group-${groupName}`,
      ariaLabel: "Remove member group",
      title: "Remove member group",
      buttonClass: "btn btn-outline-danger btn-sm",
      iconClass: "fas fa-user-minus",
      disabled: actionSubmitting.value,
      onClick: () => openConfirmModal("remove_member_group", undefined, groupName),
    },
    ...(isExistingSponsorGroup
      ? []
      : [
          {
            key: `promote-member-group-${groupName}`,
            ariaLabel: "Promote group to Team Lead",
            title: "Promote this member group to Team Lead",
            buttonClass: "btn btn-outline-primary btn-sm",
            iconClass: "fas fa-person-arrow-up-from-line",
            disabled: actionSubmitting.value,
            onClick: () => openConfirmModal("promote_member_group", undefined, groupName),
          },
        ]),
  ];
}

function sponsorGroupActions(groupName: string): Array<{
  key: string;
  ariaLabel: string;
  title: string;
  buttonClass: string;
  iconClass: string;
  disabled?: boolean;
  onClick: () => void;
}> {
  if (!groupInfo.value?.is_sponsor) {
    return [];
  }

  return [
    {
      key: `demote-sponsor-group-${groupName}`,
      ariaLabel: "Remove Team Lead",
      title: "Remove Team Lead role from this group",
      buttonClass: "btn btn-outline-danger btn-sm",
      iconClass: "fas fa-person-arrow-down-to-line",
      disabled: actionSubmitting.value,
      onClick: () => openConfirmModal("demote_sponsor_group", undefined, groupName),
    },
  ];
}

async function load(pushState: boolean): Promise<void> {
  const [groupInfoLoaded] = await Promise.all([
    runInfo(
      () => getJson<GroupInfoResponse>(props.bootstrap.infoApiUrl),
      (data) => {
        groupInfo.value = data.group;
      },
      "Unable to load group details right now.",
    ),
    loadLeaders(false),
    loadMembers(false),
  ]);
  if (groupInfoLoaded) {
    syncHistory(routeUrl(), pushState);
  }
}

async function loadLeaders(pushState: boolean): Promise<void> {
  const query = routeQuery(buildRouteUrl("/", { page: leadersPage.value }));
  await runLeaders(
    () => getJson<GroupLeadersResponse>(`${props.bootstrap.leadersApiUrl}${query}`),
    (data) => {
      leadersPayload.value = data.leaders;
      leadersPage.value = data.leaders.pagination.page;
      if (pushState) {
        syncHistory(routeUrl(), true);
      }
    },
    "Unable to load team leads right now.",
  );
}

async function loadMembers(pushState: boolean): Promise<void> {
  const query = routeQuery(buildRouteUrl("/", { q: q.value, page: currentPage.value }));
  await runMembers(
    () => getJson<GroupMembersResponse>(`${props.bootstrap.membersApiUrl}${query}`),
    (data) => {
      membersPayload.value = { ...data.members, member_groups: data.member_groups };
      q.value = data.members.q;
      currentPage.value = data.members.pagination.page;
      if (pushState) {
        syncHistory(routeUrl(), true);
      }
    },
    "Unable to load members right now.",
  );
}

async function postAction(action: GroupPostAction, options?: { username?: string; groupName?: string }): Promise<void> {
  actionSubmitting.value = true;
  actionError.value = "";
  actionMessage.value = "";
  const result = await postJson(
    props.bootstrap.actionUrl,
    { action, username: options?.username || undefined, group_name: options?.groupName || undefined },
    "Unable to apply this action right now.",
  );
  if (result.ok) {
    actionMessage.value = DONE_MESSAGES[action](options?.username || options?.groupName || "");
    await load(false);
  } else {
    actionError.value = result.error;
  }
  actionSubmitting.value = false;
}

async function onMemberPageChange(pageNumber: number): Promise<void> {
  currentPage.value = pageNumber;
  await loadMembers(true);
}

async function onLeaderPageChange(pageNumber: number): Promise<void> {
  leadersPage.value = pageNumber;
  await loadLeaders(true);
}

async function onMemberSearch(): Promise<void> {
  currentPage.value = 1;
  await loadMembers(true);
}

async function addMemberAction(event: Event): Promise<void> {
  event.preventDefault();
  if (!addMemberUsername.value.trim()) {
    return;
  }
  await postAction("add_member", { username: addMemberUsername.value.trim() });
  addMemberUsername.value = "";
}

async function addMemberGroupAction(event: Event): Promise<void> {
  event.preventDefault();
  if (!addMemberGroupName.value.trim()) {
    return;
  }
  await postAction("add_member_group", { groupName: addMemberGroupName.value.trim() });
  addMemberGroupName.value = "";
}

function openConfirmModal(action: GroupAction, username?: string, groupName?: string): void {
  pendingAction.value = { action, username: username || "", groupName: groupName || "" };
  confirmModalOpen.value = true;
}

function closeConfirmModal(): void {
  confirmModalOpen.value = false;
  pendingAction.value = { action: "", username: "", groupName: "" };
}

async function confirmAndAct(): Promise<void> {
  // The dialog is only open for an action.
  const action = pendingAction.value.action as GroupAction;
  const username = pendingAction.value.username;
  const groupName = pendingAction.value.groupName;
  closeConfirmModal();
  await postAction(action, { username: username || undefined, groupName: groupName || undefined });
}

function confirmModalId(): string {
  if (pendingAction.value.action === "leave") {
    return "leave-group-modal";
  }
  if (pendingAction.value.action === "stop_sponsoring") {
    return "stop-sponsoring-modal";
  }
  if (pendingAction.value.action === "remove_member") {
    return "remove-member-modal";
  }
  return "group-action-confirm-modal";
}

function confirmModalTitle(): string {
  if (pendingAction.value.action === "leave") {
    return "Leave group?";
  }
  if (pendingAction.value.action === "stop_sponsoring") {
    return "Stop being a Team Lead?";
  }
  if (pendingAction.value.action === "remove_member") {
    return "Remove member?";
  }
  if (pendingAction.value.action === "remove_member_group") {
    return "Remove member group?";
  }
  if (pendingAction.value.action === "promote_member") {
    return "Promote member to Team Lead?";
  }
  if (pendingAction.value.action === "promote_member_group") {
    return "Promote member group to Team Lead?";
  }
  // demote_sponsor and demote_sponsor_group
  return "Demote Team Lead?";
}

function confirmModalBody(): string {
  const username = pendingAction.value.username;
  const groupName = pendingAction.value.groupName;
  if (pendingAction.value.action === "leave") {
    return "Are you sure you want to leave this group?";
  }
  if (pendingAction.value.action === "stop_sponsoring") {
    return "Are you sure you want to stop being a Team Lead for this group?";
  }
  if (pendingAction.value.action === "remove_member") {
    return `Remove ${username} from this group?`;
  }
  if (pendingAction.value.action === "remove_member_group") {
    return `Remove ${groupName} from this group?`;
  }
  if (pendingAction.value.action === "promote_member") {
    return `Promote ${username} to Team Lead for this group?`;
  }
  if (pendingAction.value.action === "promote_member_group") {
    return `Promote ${groupName} to Team Lead for this group?`;
  }
  if (pendingAction.value.action === "demote_sponsor") {
    return `Remove Team Lead access for ${username}?`;
  }
  // demote_sponsor_group
  return `Remove Team Lead access for ${groupName}?`;
}
</script>

<template>
  <div data-group-detail-vue-root>
    <div v-if="error" class="text-danger mb-3">{{ error }}</div>
    <div v-else-if="isLoading && !groupInfo" class="text-muted mb-3">Loading group details...</div>
    <template v-else-if="groupInfo">
      <!-- The page header's title is server-rendered; what needs the loaded group goes beside it. -->
      <Teleport to="[data-group-detail-member-count]">{{ membersCount }} {{ plural(membersCount, "member") }}</Teleport>
      <Teleport to="[data-group-detail-header-actions]">
        <button
          v-if="groupInfo.is_member"
          type="button"
          class="btn btn-sm btn-outline-danger"
          :disabled="actionSubmitting"
          @click="openConfirmModal('leave')"
        >Leave group</button>
      </Teleport>

      <div v-if="actionMessage" class="alert alert-success" role="status">{{ actionMessage }}</div>
      <div v-if="actionError" class="alert alert-danger">{{ actionError }}</div>

      <!-- Main content with responsive layout: col-lg-8 for sponsors, col-lg-12 for non-sponsors -->
      <div class="row">
        <!-- Main content column -->
        <div :class="groupInfo.is_sponsor ? 'col-lg-8' : 'col-lg-12'">
          <!-- Group Info Card -->
          <div class="card">
            <div class="card-header d-flex align-items-center" style="gap: .5rem;">
              <h3 class="card-title mb-0">Group info</h3>
              <div v-if="groupInfo.is_sponsor" class="card-tools ms-auto">
                <a :href="groupEditHref(groupInfo.cn)" class="btn btn-sm btn-outline-primary" title="Edit group details">
                  <i class="fas fa-edit me-1"></i> Edit group
                </a>
              </div>
            </div>
            <ul class="list-group list-group-flush">
              <li v-if="groupInfo.description" class="list-group-item d-flex justify-content-between align-items-center">
                <strong class="profile-attr-label me-2" title="Description"><i class="fas fa-align-left"></i> Description</strong>
                <div class="profile-attr-value text-end">{{ groupInfo.description }}</div>
              </li>

              <li v-if="groupInfo.fas_url" class="list-group-item d-flex justify-content-between align-items-center">
                <strong class="profile-attr-label" title="URL"><i class="fas fa-link"></i> URL</strong>
                <div class="profile-attr-value text-end"><ExternalLink :url="groupInfo.fas_url" new-tab /></div>
              </li>

              <li v-if="groupInfo.fas_mailing_list" class="list-group-item d-flex justify-content-between align-items-center">
                <strong class="profile-attr-label" title="Mailing list"><i class="fas fa-envelope"></i> Mailing list</strong>
                <div class="profile-attr-value text-end"><a :href="`mailto:${groupInfo.fas_mailing_list}`">{{ groupInfo.fas_mailing_list }}</a></div>
              </li>

              <li v-if="groupInfo.fas_irc_channels.length" class="list-group-item d-flex justify-content-between">
                <strong class="profile-attr-label" title="Chat channels"><i class="fas fa-comments"></i> Chat</strong>
                <div class="profile-attr-value text-end">
                  <div v-for="item in groupChatLinks" :key="item.raw" class="mb-0 font-monospace profile-chat-item">
                    <a v-if="item.link" :href="item.link.href" :target="item.link.external ? '_blank' : undefined" :title="item.link.title" rel="noopener noreferrer">{{ item.link.display }}</a>
                    <template v-else>{{ item.raw }}</template>
                  </div>
                </div>
              </li>

              <li v-if="groupInfo.fas_discussion_url" class="list-group-item d-flex justify-content-between align-items-center">
                <strong class="profile-attr-label" title="Discussion URL"><i class="far fa-comment-dots"></i> Discussion</strong>
                <div class="profile-attr-value text-end"><ExternalLink :url="groupInfo.fas_discussion_url" new-tab /></div>
              </li>

              <li v-if="groupInfo.required_agreements.length" class="list-group-item d-flex justify-content-between">
                <strong class="profile-attr-label" title="Required agreements"><i class="fas fa-file-signature"></i> Agreements</strong>
                <!-- A badge never wraps by itself, and agreement names are long for a phone. -->
                <div class="profile-attr-value text-end" style="min-width: 0;">
                  <div v-for="a in groupInfo.required_agreements" :key="a.cn" class="mb-1">
                    <span v-if="a.signed" class="badge text-bg-success text-wrap text-break">{{ a.cn }} (Signed)</span>
                    <a v-else :href="agreementDetailHref(a.cn)" class="badge text-bg-warning text-wrap text-break">{{ a.cn }} (Unsigned)</a>
                  </div>
                  <div class="small text-muted mt-1">
                    Sign agreements in <a :href="bootstrap.agreementsListUrl">Settings → Agreements</a>.
                  </div>
                </div>
              </li>

              <li v-if="!groupInfo.description && !groupInfo.fas_url && !groupInfo.fas_mailing_list && !groupInfo.fas_irc_channels.length && !groupInfo.fas_discussion_url && !groupInfo.required_agreements.length" class="list-group-item text-muted text-center py-4">No group info available.</li>
            </ul>
          </div>

          <GroupJoinLine
            v-if="!groupInfo.is_member && !groupInfo.is_sponsor"
            :lead-usernames="groupInfo.lead_usernames"
            :chat-channels="groupInfo.fas_irc_channels"
            :mailing-list="groupInfo.fas_mailing_list"
            :discussion-url="groupInfo.fas_discussion_url"
            :chat-config="bootstrap.chatConfig"
          />
        </div>

        <!-- Right sidebar for sponsors only (col-lg-4) -->
        <div v-if="groupInfo.is_sponsor" class="col-lg-4">
          <div class="card">
            <div class="card-header">
              <h3 class="card-title">Team membership</h3>
            </div>
            <div class="card-body">
              <form class="mb-2" data-member-user-form="true" @submit.prevent="addMemberAction">
                <div class="d-flex align-items-stretch" style="gap: .5rem;">
                  <div class="flex-grow-1" style="min-width: 0;">
                    <RemoteSelect
                      name="username"
                      :value="addMemberUsername"
                      label=""
                      :ajax-url="bootstrap.userSearchApiUrl"
                      placeholder="Add member by username"
                      :minimum-input-length="1"
                      :to-choices="userChoices"
                      :disabled="actionSubmitting"
                      @change="addMemberUsername = $event.id"
                    />
                  </div>
                  <GuardedButton
                    class="btn btn-primary"
                    type="submit"
                    wrapper-class="d-flex"
                    :blocked-reason="addMemberUsername.trim() ? '' : 'Select a user first.'"
                    :busy="actionSubmitting"
                    title="Add this user to the group"
                  >Add</GuardedButton>
                </div>
              </form>

              <form class="mb-2" data-member-group-form="true" @submit.prevent="addMemberGroupAction">
                <div class="d-flex align-items-stretch" style="gap: .5rem;">
                  <div class="flex-grow-1" style="min-width: 0;">
                    <RemoteSelect
                      name="group_name"
                      :value="addMemberGroupName"
                      label=""
                      :ajax-url="bootstrap.groupSearchApiUrl"
                      placeholder="Add member group by name"
                      :minimum-input-length="1"
                      :to-choices="groupChoices"
                      :disabled="actionSubmitting"
                      @change="addMemberGroupName = $event.id"
                    />
                  </div>
                  <GuardedButton
                    class="btn btn-primary"
                    type="submit"
                    wrapper-class="d-flex"
                    :blocked-reason="addMemberGroupName.trim() ? '' : 'Select a group first.'"
                    :busy="actionSubmitting"
                    title="Add group"
                  >Add group</GuardedButton>
                </div>
              </form>

              <button
                type="button"
                class="btn btn-outline-secondary btn-sm w-100"
                :disabled="actionSubmitting"
                @click="openConfirmModal('stop_sponsoring')"
                title="Remove your Team Lead role in this group"
              >Stop being a Team Lead</button>

              <small v-if="groupInfo.required_agreements.length" class="text-muted d-block mt-2">
                Users must have signed required agreements before being added.
              </small>
            </div>
          </div>
        </div>
      </div>

      <!-- Team Leads section (full width below columns) -->
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ plural(leadersPagination?.count ?? 0, "Team Lead") }}</h3>
        </div>
        <div class="card-body">
          <WidgetGrid
            :items="leaderItems"
            :is-loading="leadersLoading"
            :error="leadersError"
            empty-message="No Team Leads found."
            :pagination="leadersPagination"
            :build-page-href="buildLeadersPageHref"
            @page-change="onLeaderPageChange"
          >
            <template #item="{ item }">
              <div v-if="isLeaderGroup(asLeaderItem(item))" class="position-relative mb-4">
                <button
                  v-for="(action, index) in sponsorGroupActions(asLeaderGroup(item).cn)"
                  :key="action.key"
                  type="button"
                  :aria-label="action.ariaLabel"
                  :title="action.title"
                  :class="`${action.buttonClass} position-absolute`"
                  :style="groupActionButtonStyle(index)"
                  :disabled="action.disabled"
                  @click="action.onClick"
                >
                  <i :class="action.iconClass" />
                </button>
                <a :href="groupDetailUrl(asLeaderGroup(item).cn)" class="card" style="text-decoration: none; color: inherit;">
                  <div class="card-body">
                    <h5 class="card-title">{{ asLeaderGroup(item).cn }}</h5>
                    <p class="card-text small text-muted">Group</p>
                  </div>
                </a>
              </div>
              <WidgetUser
                v-else
                :username="asLeaderUser(item).username"
                :full-name="asLeaderUser(item).full_name"
                :avatar-url="asLeaderUser(item).avatar_url"
                :dimmed="isUnsigned(asLeaderUser(item).username)"
                :secondary-text="isUnsigned(asLeaderUser(item).username) ? 'Unsigned' : undefined"
                :actions="sponsorActions(asLeaderUser(item).username)"
              />
            </template>
          </WidgetGrid>
        </div>
      </div>

      <!-- Members section (full width) -->
      <div class="card">
        <div class="card-header d-flex align-items-center" style="gap: .5rem;">
          <h3 class="card-title mb-0">{{ plural(membersCount, "Member") }}</h3>
          <div class="card-tools ms-auto">
            <SearchInput
              v-model="q"
              name="q"
              placeholder="Search members..."
              label="Search members"
              submit-title="Search group members"
              @submit="onMemberSearch"
            />
          </div>
        </div>

        <div class="card-body">
          <WidgetGrid
            :items="memberGridItems"
            :is-loading="membersLoading"
            :error="membersError"
            empty-message="No members found."
            :pagination="membersPagination"
            :build-page-href="buildPageHref"
            @page-change="onMemberPageChange"
          >
            <template #item="{ item }">
              <div v-if="isMemberGridGroup(asMemberGridItem(item))" class="position-relative mb-4">
                <button
                  v-for="(action, index) in memberGroupActions(asMemberGridGroup(item).cn)"
                  :key="action.key"
                  type="button"
                  :aria-label="action.ariaLabel"
                  :title="action.title"
                  :class="`${action.buttonClass} position-absolute`"
                  :style="groupActionButtonStyle(index)"
                  :disabled="action.disabled"
                  @click="action.onClick"
                >
                  <i :class="action.iconClass" />
                </button>
                <a :href="groupDetailUrl(asMemberGridGroup(item).cn)" class="card" style="text-decoration: none; color: inherit;">
                  <div class="card-body d-flex flex-column">
                    <h5 class="card-title">{{ asMemberGridGroup(item).cn }}</h5>
                    <p class="card-text small text-muted mb-0">Group</p>
                  </div>
                </a>
              </div>
              <WidgetUser
                v-else
                :username="asMemberGridUser(item).username"
                :full-name="asMemberGridUser(item).full_name"
                :avatar-url="asMemberGridUser(item).avatar_url"
                :dimmed="isUnsigned(asMemberGridUser(item).username)"
                :secondary-text="isUnsigned(asMemberGridUser(item).username) ? 'Unsigned' : undefined"
                :actions="memberActions(asMemberGridUser(item))"
              />
            </template>
            </WidgetGrid>
          </div>
        </div>

      <ConfirmModal
        v-if="confirmModalOpen"
        :id="confirmModalId()"
        :title="confirmModalTitle()"
        confirm-label="Confirm"
        confirm-class="btn-primary"
        :busy="actionSubmitting"
        @confirm="confirmAndAct"
        @close="closeConfirmModal"
      >
        <p class="mb-0">{{ confirmModalBody() }}</p>
      </ConfirmModal>
    </template>
  </div>
</template>
