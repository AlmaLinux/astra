import type { ChatDefaults } from "../shared/chatListCodec";
import { readDatasetString } from "../shared/dataset";

export interface GroupFormPayload {
  cn: string;
  description: string;
  fas_url: string;
  fas_mailing_list: string;
  fas_discussion_url: string;
  fas_irc_channels: string[];
}

export interface GroupFormGetResponse {
  group: GroupFormPayload;
}

export interface GroupFormBootstrap {
  apiUrl: string;
  detailUrl: string;
  chatDefaults: ChatDefaults;
}

export function readGroupFormBootstrap(root: HTMLElement): GroupFormBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.groupFormApiUrl);
  const detailUrl = readDatasetString(root.dataset.groupFormDetailUrl);
  if (!apiUrl || !detailUrl) {
    return null;
  }
  return {
    apiUrl,
    detailUrl,
    chatDefaults: {
      mattermostServer: readDatasetString(root.dataset.groupFormChatMattermostDefaultServer),
      mattermostTeam: readDatasetString(root.dataset.groupFormChatMattermostDefaultTeam),
      ircServer: readDatasetString(root.dataset.groupFormChatIrcDefaultServer),
      matrixServer: readDatasetString(root.dataset.groupFormChatMatrixDefaultServer),
    },
  };
}
