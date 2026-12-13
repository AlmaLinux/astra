import { errorMessage, getJson } from "../shared/http";
import { normalizeServerForm, type ServerForm, type ServerFormApiPayload, type ServerFormField } from "../shared/serverForm";

export type OrganizationFormMode = "create" | "edit";

export interface OrganizationFormBootstrap {
  mode: OrganizationFormMode;
  apiUrl: string;
  submitUrl: string;
  cancelUrl: string;
  // Where a creator who becomes the representative goes next; only the create page has one.
  membershipRequestUrlTemplate: string;
  // Empty unless the viewer may pick the representative.
  representativeSearchUrl: string;
  privacyPolicyUrl: string;
}

export interface OrganizationFormPayload {
  logoUrl: string;
  representativeFullName: string;
  form: ServerForm;
}

interface OrganizationFormApiPayload {
  logo_url: string;
  representative_full_name: string;
  form: ServerFormApiPayload<ServerFormField>;
}

// The submit APIs' answer beyond the shared {ok, error, errors} contract.
export interface OrganizationFormSubmitResponse {
  id: number;
  // Only from create: whether the creator became the representative.
  is_representative?: boolean;
}

export async function fetchOrganizationFormPayload(apiUrl: string): Promise<OrganizationFormPayload> {
  const payload = await getJson<OrganizationFormApiPayload>(apiUrl).catch((caught: unknown) => {
    throw new Error(errorMessage(caught, "Unable to load the organization form right now."));
  });
  return {
    logoUrl: payload.logo_url,
    representativeFullName: payload.representative_full_name,
    form: normalizeServerForm(payload.form),
  };
}

export function readOrganizationFormBootstrap(root: HTMLElement): OrganizationFormBootstrap | null {
  const data = root.dataset;
  const mode = data.organizationFormMode === "edit" ? "edit" : "create";
  const bootstrap: OrganizationFormBootstrap = {
    mode,
    apiUrl: String(data.organizationFormApiUrl || "").trim(),
    submitUrl: String(data.organizationFormSubmitUrl || "").trim(),
    cancelUrl: String(data.organizationFormCancelUrl || "").trim(),
    membershipRequestUrlTemplate: String(data.organizationFormMembershipRequestUrlTemplate || "").trim(),
    representativeSearchUrl: String(data.organizationFormRepresentativeSearchUrl || "").trim(),
    privacyPolicyUrl: String(data.organizationFormPrivacyPolicyUrl || "").trim(),
  };
  const required = [
    bootstrap.apiUrl,
    bootstrap.submitUrl,
    bootstrap.cancelUrl,
    bootstrap.privacyPolicyUrl,
    ...(mode === "create" ? [bootstrap.membershipRequestUrlTemplate] : []),
  ];
  return required.every(Boolean) ? bootstrap : null;
}
