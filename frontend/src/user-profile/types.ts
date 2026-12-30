import type { ChatLinkConfig } from "../shared/chatLinks";
import type { MembershipCardNotes } from "../shared/components/MembershipCard.vue";
import type { MembershipEntryData, MembershipTypeData } from "../shared/components/MembershipEntryItem.vue";
import type { MembershipPendingEntry } from "../shared/components/MembershipPendingItem.vue";
import type { MembershipReplacingEntry } from "../shared/components/MembershipReplacingRequest.vue";
import { readDatasetBoolean, readDatasetString } from "../shared/dataset";

export interface UserProfileSocialProfile {
  platform: string;
  urls: string[];
}

export interface UserProfileSummaryBootstrap {
  full_name: string;
  username: string;
  email: string;
  avatar_url: string;
  viewer_is_membership_committee: boolean;
  country_code: string;
  pronouns: string;
  locale: string;
  timezone_name: string;
  irc_nicks: string[];
  social_profiles: UserProfileSocialProfile[];
  website_urls: string[];
  rss_urls: string[];
  rhbz_email: string;
  github_username: string;
  gitlab_username: string;
  gpg_keys: string[];
  ssh_keys: string[];
  is_self: boolean;
}

export interface UserProfileGroupItem {
  cn: string;
  role: "member" | "sponsor";
}

export interface UserProfileMissingAgreementItem {
  cn: string;
  required_by: string[];
}

export interface UserProfileGroupsBootstrap {
  username: string;
  groups: UserProfileGroupItem[];
  agreements: string[];
  missing_agreements: UserProfileMissingAgreementItem[];
  is_self: boolean;
}

export interface UserProfileActionItem {
  id: string;
  request_id?: number;
  agreement_cn?: string;
}

export interface UserProfileAccountSetup {
  required_actions: UserProfileActionItem[];
  required_is_rfi: boolean;
  recommended_actions: UserProfileActionItem[];
}

export interface UserProfileMembershipManagementAction {
  updateUrlTemplate: string;
  terminateUrlTemplate: string;
}

export interface UserProfileMembershipSection {
  show_card: boolean;
  username: string;
  can_view_history: boolean;
  can_request_any: boolean;
  is_owner: boolean;
  entries: MembershipEntryData[];
  pending_entries: UserProfilePendingEntry[];
}

// An organization's request also says what it replaces (null for a first sponsorship and on personal ones).
export interface UserProfilePendingEntry extends MembershipPendingEntry {
  replaces_membership_type_code?: string | null;
  replaced_membership?: { membership_type: MembershipTypeData; expires_at: string } | null;
  dues?: MembershipReplacingEntry["dues"];
}

export interface UserProfileResponse {
  summary: UserProfileSummaryBootstrap;
  groups: UserProfileGroupsBootstrap;
  membership: UserProfileMembershipSection;
  account_setup: UserProfileAccountSetup;
}

export interface UserProfileBootstrap {
  apiUrl: string;
  chatConfig: ChatLinkConfig;
  settingsProfileUrl: string;
  settingsCountryCodeUrl: string;
  settingsEmailsUrl: string;
  membershipHistoryUrlTemplate: string;
  membershipRequestUrl: string;
  membershipManagement: UserProfileMembershipManagementAction;
  // Null when the viewer may not read the committee's notes.
  membershipNotes: MembershipCardNotes | null;
  agreementsUrlTemplate: string;
  agreementDetailUrlTemplate: string;
  groupsUrl: string;
}

export function readUserProfileBootstrap(root: HTMLElement): UserProfileBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.userProfileApiUrl);
  const chatIrcDefaultServer = readDatasetString(root.dataset.userProfileChatIrcDefaultServer);
  const chatMatrixDefaultServer = readDatasetString(root.dataset.userProfileChatMatrixDefaultServer);
  const chatMattermostDefaultServer = readDatasetString(root.dataset.userProfileChatMattermostDefaultServer);
  const chatMattermostDefaultTeam = readDatasetString(root.dataset.userProfileChatMattermostDefaultTeam);
  const chatMatrixToArgs = readDatasetString(root.dataset.userProfileChatMatrixToArgs);
  const settingsProfileUrl = readDatasetString(root.dataset.userProfileSettingsProfileUrl);
  const settingsCountryCodeUrl = readDatasetString(root.dataset.userProfileSettingsCountryCodeUrl);
  const settingsEmailsUrl = readDatasetString(root.dataset.userProfileSettingsEmailsUrl);
  const membershipHistoryUrlTemplate = readDatasetString(root.dataset.userProfileMembershipHistoryUrlTemplate);
  const membershipRequestUrl = readDatasetString(root.dataset.userProfileMembershipRequestUrl);
  const membershipUpdateUrlTemplate = readDatasetString(root.dataset.userProfileMembershipUpdateUrlTemplate);
  const membershipTerminateUrlTemplate = readDatasetString(root.dataset.userProfileMembershipTerminateUrlTemplate);
  const membershipNotesSummaryUrl = readDatasetString(root.dataset.userProfileMembershipNotesSummaryUrl);
  const membershipNotesDetailUrl = readDatasetString(root.dataset.userProfileMembershipNotesDetailUrl);
  const membershipNotesAddUrl = readDatasetString(root.dataset.userProfileMembershipNotesAddUrl);
  const membershipNotesCanView = readDatasetBoolean(root.dataset.userProfileMembershipNotesCanView);
  const membershipNotesCanWrite = readDatasetBoolean(root.dataset.userProfileMembershipNotesCanWrite);
  const agreementsUrlTemplate = readDatasetString(root.dataset.userProfileAgreementsUrlTemplate);
  const agreementDetailUrlTemplate = readDatasetString(root.dataset.userProfileAgreementDetailUrlTemplate);
  const groupsUrl = readDatasetString(root.dataset.userProfileGroupsUrl);
  if (
    !apiUrl
    || !chatIrcDefaultServer
    || !chatMatrixDefaultServer
    || !chatMattermostDefaultServer
    || !chatMattermostDefaultTeam
    || !settingsProfileUrl
    || !settingsCountryCodeUrl
    || !settingsEmailsUrl
    || !membershipHistoryUrlTemplate
    || !membershipRequestUrl
    || !membershipUpdateUrlTemplate
    || !membershipTerminateUrlTemplate
    || !membershipNotesSummaryUrl
    || !membershipNotesDetailUrl
    || !membershipNotesAddUrl
    || !agreementsUrlTemplate
    || !agreementDetailUrlTemplate
    || !groupsUrl
  ) {
    return null;
  }
  return {
    apiUrl,
    chatConfig: {
      irc: { defaultServer: chatIrcDefaultServer },
      matrix: { defaultServer: chatMatrixDefaultServer },
      mattermost: { defaultServer: chatMattermostDefaultServer, defaultTeam: chatMattermostDefaultTeam },
      matrixToArgs: chatMatrixToArgs,
    },
    settingsProfileUrl,
    settingsCountryCodeUrl,
    settingsEmailsUrl,
    membershipHistoryUrlTemplate,
    membershipRequestUrl,
    membershipManagement: {
      updateUrlTemplate: membershipUpdateUrlTemplate,
      terminateUrlTemplate: membershipTerminateUrlTemplate,
    },
    membershipNotes: membershipNotesCanView
      ? {
          summaryUrl: membershipNotesSummaryUrl,
          detailUrl: membershipNotesDetailUrl,
          addUrl: membershipNotesAddUrl,
          canWrite: membershipNotesCanWrite,
          targetType: "user",
          target: "",
        }
      : null,
    agreementsUrlTemplate,
    agreementDetailUrlTemplate,
    groupsUrl,
  };
}