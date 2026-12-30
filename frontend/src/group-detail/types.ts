import type { ChatLinkConfig } from "../shared/chatLinks";
import { readDatasetString } from "../shared/dataset";
import type { PaginationPayload } from "../shared/pagination";
import type { UserSummaryWithAvatar } from "../shared/types";

export interface GroupMemberItem extends UserSummaryWithAvatar {
  is_leader?: boolean;
}

export interface GroupMemberGroupItem {
  cn: string;
}

export interface GroupLeaderUserItem extends UserSummaryWithAvatar {
  kind: "user";
}

export interface GroupLeaderGroupItem {
  kind: "group";
  cn: string;
}

export type GroupLeaderItem = GroupLeaderGroupItem | GroupLeaderUserItem;

export interface GroupAgreementItem {
  cn: string;
  signed: boolean;
}

export interface GroupMembersPayload {
  q: string;
  items: GroupMemberItem[];
  pagination: PaginationPayload;
}

export interface GroupMemberGroupsPayload {
  items: GroupMemberGroupItem[];
}

export interface GroupLeadersPayload {
  items: GroupLeaderItem[];
  pagination: PaginationPayload;
}

export interface GroupInfoPayload {
  cn: string;
  description: string;
  fas_url: string;
  fas_mailing_list: string;
  fas_discussion_url: string;
  fas_irc_channels: string[];
  member_count: number;
  is_member: boolean;
  is_sponsor: boolean;
  // Up to three Team Leads other than the viewer.
  lead_usernames: string[];
  required_agreements: GroupAgreementItem[];
  unsigned_usernames: string[];
}

export interface GroupInfoResponse {
  group: GroupInfoPayload;
}

export interface GroupLeadersResponse {
  leaders: GroupLeadersPayload;
}

export interface GroupMembersResponse {
  members: GroupMembersPayload;
  member_groups: GroupMemberGroupsPayload;
}

export interface GroupDetailBootstrap {
  infoApiUrl: string;
  leadersApiUrl: string;
  membersApiUrl: string;
  actionUrl: string;
  userSearchApiUrl: string;
  groupSearchApiUrl: string;
  chatConfig: ChatLinkConfig;
  currentUsername: string;
  editUrlTemplate: string;
  agreementDetailUrlTemplate: string;
  agreementsListUrl: string;
}

export function readGroupDetailBootstrap(root: HTMLElement): GroupDetailBootstrap | null {
  const infoApiUrl = readDatasetString(root.dataset.groupDetailInfoApiUrl);
  const leadersApiUrl = readDatasetString(root.dataset.groupDetailLeadersApiUrl);
  const membersApiUrl = readDatasetString(root.dataset.groupDetailMembersApiUrl);
  const actionUrl = readDatasetString(root.dataset.groupDetailActionUrl);
  const userSearchApiUrl = readDatasetString(root.dataset.groupDetailUserSearchApiUrl);
  const groupSearchApiUrl = readDatasetString(root.dataset.groupDetailGroupSearchApiUrl);
  const chatIrcDefaultServer = readDatasetString(root.dataset.groupDetailChatIrcDefaultServer);
  const chatMatrixDefaultServer = readDatasetString(root.dataset.groupDetailChatMatrixDefaultServer);
  const chatMattermostDefaultServer = readDatasetString(root.dataset.groupDetailChatMattermostDefaultServer);
  const chatMattermostDefaultTeam = readDatasetString(root.dataset.groupDetailChatMattermostDefaultTeam);
  const chatMatrixToArgs = readDatasetString(root.dataset.groupDetailChatMatrixToArgs);
  const currentUsername = readDatasetString(root.dataset.groupDetailCurrentUsername);
  const editUrlTemplate = readDatasetString(root.dataset.groupDetailEditUrlTemplate);
  const agreementDetailUrlTemplate = readDatasetString(root.dataset.groupDetailAgreementDetailUrlTemplate);
  const agreementsListUrl = readDatasetString(root.dataset.groupDetailAgreementsListUrl);
  if (
    !infoApiUrl
    || !leadersApiUrl
    || !membersApiUrl
    || !actionUrl
    || !userSearchApiUrl
    || !groupSearchApiUrl
    || !chatIrcDefaultServer
    || !chatMatrixDefaultServer
    || !chatMattermostDefaultServer
    || !chatMattermostDefaultTeam
    || !editUrlTemplate
    || !agreementDetailUrlTemplate
    || !agreementsListUrl
  ) {
    return null;
  }
  return {
    infoApiUrl,
    leadersApiUrl,
    membersApiUrl,
    actionUrl,
    userSearchApiUrl,
    groupSearchApiUrl,
    chatConfig: {
      irc: { defaultServer: chatIrcDefaultServer },
      matrix: { defaultServer: chatMatrixDefaultServer },
      mattermost: { defaultServer: chatMattermostDefaultServer, defaultTeam: chatMattermostDefaultTeam },
      matrixToArgs: chatMatrixToArgs,
    },
    currentUsername,
    editUrlTemplate,
    agreementDetailUrlTemplate,
    agreementsListUrl,
  };
}
