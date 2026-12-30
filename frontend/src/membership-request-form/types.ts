import { readDatasetString } from "../shared/dataset";
import { getJson } from "../shared/http";
import { normalizeServerForm, type ServerForm, type ServerFormApiPayload, type ServerFormField } from "../shared/serverForm";

export interface MembershipRequestFormOption {
  value: string;
  label: string;
  selected: boolean;
  disabled: boolean;
  category: string;
}

export interface MembershipRequestFormOptionGroup {
  label: string | null;
  options: MembershipRequestFormOption[];
}

type MembershipRequestBaseField = ServerFormField<"text" | "textarea" | "select">;

export interface MembershipRequestFormField extends MembershipRequestBaseField {
  label: string;
  helpText: string;
  optionGroups: MembershipRequestFormOptionGroup[];
}

// An open request that keeps another membership from being requested.
export interface MembershipBlockingRequest {
  id: number;
  status: string;
  membershipTypeName: string;
}

export interface MembershipRequestFormPayload {
  organization: { id: number; name: string } | null;
  noTypesAvailable: boolean;
  blockingRequests: MembershipBlockingRequest[];
  prefillTypeUnavailableName: string | null;
  form: ServerForm<MembershipRequestFormField>;
}

interface MembershipRequestFormApiPayload {
  organization: { id: number; name: string } | null;
  no_types_available: boolean;
  blocking_requests: Array<{ id: number; status: string; membership_type_name: string }>;
  prefill_type_unavailable_name: string | null;
  form: ServerFormApiPayload<
    MembershipRequestBaseField & {
      label: string;
      help_text: string;
      option_groups?: MembershipRequestFormOptionGroup[];
    }
  >;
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
    noTypesAvailable: payload.no_types_available,
    blockingRequests: payload.blocking_requests.map(({ membership_type_name, ...entry }) => ({
      ...entry,
      membershipTypeName: membership_type_name,
    })),
    prefillTypeUnavailableName: payload.prefill_type_unavailable_name,
    form: normalizeServerForm(payload.form, ({ help_text, option_groups, ...field }) => ({
      ...field,
      helpText: help_text,
      optionGroups: option_groups || [],
    })),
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