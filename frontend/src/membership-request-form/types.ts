import { readDatasetString } from "../shared/dataset";
import { getJson } from "../shared/http";
import { normalizeServerForm, type ServerForm, type ServerFormApiPayload, type ServerFormField } from "../shared/serverForm";

type MembershipRequestBaseField = ServerFormField<"text" | "textarea" | "select">;

export interface MembershipRequestFormField extends MembershipRequestBaseField {
  label: string;
  helpText: string;
}

// A type on offer. `held` and `after` are set when a membership of its category is held already.
export interface MembershipTypeChoice {
  code: string;
  name: string;
  description: string;
  category: string;
  annualDuesUsd: number;
  held: { code: string; name: string; expiresAt: string; duesUsd: number | null } | null;
  // What an approval would write. No expiry: the term would start on the approval.
  after: { expiresAt: string | null; duesUsd: number | null } | null;
}

interface MembershipTypeChoiceApi {
  code: string;
  name: string;
  description: string;
  category: string;
  annual_dues_usd: number;
  held: { code: string; name: string; expires_at: string; dues_usd: number | null } | null;
  after: { expires_at: string | null; dues_usd: number | null } | null;
}

// An open request that keeps another membership from being requested.
export interface MembershipBlockingRequest {
  id: number;
  status: string;
  membershipTypeName: string;
}

export interface MembershipRequestFormPayload {
  organization: { id: number; name: string } | null;
  // Whose membership is requested, and how long one approval lasts.
  targetName: string;
  validityDays: number;
  membershipTypes: MembershipTypeChoice[];
  noTypesAvailable: boolean;
  blockingRequests: MembershipBlockingRequest[];
  prefillTypeUnavailableName: string | null;
  form: ServerForm<MembershipRequestFormField>;
}

interface MembershipRequestFormApiPayload {
  organization: { id: number; name: string } | null;
  target_name: string;
  validity_days: number;
  membership_types: MembershipTypeChoiceApi[];
  no_types_available: boolean;
  blocking_requests: Array<{ id: number; status: string; membership_type_name: string }>;
  prefill_type_unavailable_name: string | null;
  form: ServerFormApiPayload<MembershipRequestBaseField & { label: string; help_text: string }>;
}

export interface MembershipRequestFormBootstrap {
  apiUrl: string;
  cancelUrl: string;
  submitUrl: string;
  privacyPolicyUrl: string;
}

// The submit API's answers beyond the shared {ok, error, errors} contract.
export interface MembershipRequestSubmitResponse {
  id?: number;
  // Set when a request in the same category is already awaiting review.
  existing_request_id?: number;
}

function normalizeApiPayload(payload: MembershipRequestFormApiPayload): MembershipRequestFormPayload {
  return {
    organization: payload.organization,
    targetName: payload.target_name,
    validityDays: payload.validity_days,
    membershipTypes: payload.membership_types.map(({ annual_dues_usd, held, after, ...choice }) => ({
      ...choice,
      annualDuesUsd: annual_dues_usd,
      held: held && { code: held.code, name: held.name, expiresAt: held.expires_at, duesUsd: held.dues_usd },
      after: after && { expiresAt: after.expires_at, duesUsd: after.dues_usd },
    })),
    noTypesAvailable: payload.no_types_available,
    blockingRequests: payload.blocking_requests.map(({ membership_type_name, ...entry }) => ({
      ...entry,
      membershipTypeName: membership_type_name,
    })),
    prefillTypeUnavailableName: payload.prefill_type_unavailable_name,
    form: normalizeServerForm(payload.form, ({ help_text, ...field }) => ({ ...field, helpText: help_text })),
  };
}

export async function fetchMembershipRequestFormPayload(apiUrl: string): Promise<MembershipRequestFormPayload> {
  return normalizeApiPayload(await getJson<MembershipRequestFormApiPayload>(apiUrl));
}

export function readMembershipRequestFormBootstrap(root: HTMLElement): MembershipRequestFormBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.membershipRequestFormApiUrl);
  const cancelUrl = readDatasetString(root.dataset.membershipRequestFormCancelUrl);
  const submitUrl = readDatasetString(root.dataset.membershipRequestFormSubmitUrl);
  const privacyPolicyUrl = readDatasetString(root.dataset.membershipRequestFormPrivacyPolicyUrl);
  if (!apiUrl || !cancelUrl || !submitUrl || !privacyPolicyUrl) {
    return null;
  }
  return {
    apiUrl,
    cancelUrl,
    submitUrl,
    privacyPolicyUrl,
  };
}