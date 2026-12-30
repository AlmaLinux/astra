// RemoteSelect choices built from the search APIs' `{users: [...]}` and `{groups: [...]}` payloads.
import type { SelectChoice } from "./components/RemoteSelect.vue";
import { userLabel } from "./userLabel";

// Long group descriptions would wrap the dropdown rows.
const GROUP_DESCRIPTION_MAX_LENGTH = 72;

export function userChoices(payload: unknown): SelectChoice[] {
  const users = (payload as { users?: Array<{ username: string; full_name: string }> } | null)?.users ?? [];
  return users.map((user) => ({ id: user.username, text: userLabel(user.username, user.full_name) }));
}

/** `userChoices` where somebody who already represents an organization can't be picked. */
export function representativeChoices(payload: unknown): SelectChoice[] {
  const users = (payload as { users?: Array<{ represented_organization_name: string }> } | null)?.users ?? [];
  return userChoices(payload).map((choice, index) => {
    const organization = users[index].represented_organization_name;
    return organization
      ? { ...choice, disabled: true, note: `Already represents ${organization}. One person can represent one organization.` }
      : choice;
  });
}

export function groupChoices(payload: unknown): SelectChoice[] {
  const groups = (payload as { groups?: Array<{ cn: string; description: string }> } | null)?.groups ?? [];
  return groups.map((group) => {
    const description = group.description.trim();
    const shown = description.length > GROUP_DESCRIPTION_MAX_LENGTH
      ? `${description.slice(0, GROUP_DESCRIPTION_MAX_LENGTH - 3).trimEnd()}...`
      : description;
    return { id: group.cn, text: shown ? `${group.cn}: ${shown}` : group.cn };
  });
}
