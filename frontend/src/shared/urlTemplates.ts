export function fillUrlTemplate(template: string, placeholder: string, value: string | number): string {
  const encodedValue = encodeURIComponent(String(value));
  return template.split(placeholder).join(encodedValue);
}

interface SiteUrlTemplates {
  user_profile: string;
  organization_detail: string;
  organization_edit: string;
  organization_invoice: string;
  membership_request_detail: string;
  group_detail: string;
  election_detail: string;
  election_algorithm: string;
  email_template_content: string;
  login: string;
  logo: string;
}

// base.html renders these on every page (core.context_processors.site_url_templates).
function siteUrlTemplates(): SiteUrlTemplates {
  const element = document.getElementById("site-url-templates");
  if (!element?.textContent) {
    throw new Error("The page has no #site-url-templates (core/base.html renders it).");
  }
  return JSON.parse(element.textContent) as SiteUrlTemplates;
}

/** The login page (Django's `LOGIN_URL`). */
export function loginUrl(): string {
  return siteUrlTemplates().login;
}

export function userProfileUrl(username: string): string {
  return fillUrlTemplate(siteUrlTemplates().user_profile, "__username__", username);
}

export function organizationDetailUrl(organizationId: string | number): string {
  return fillUrlTemplate(siteUrlTemplates().organization_detail, "__organization_id__", organizationId);
}

export function organizationEditUrl(organizationId: string | number): string {
  return fillUrlTemplate(siteUrlTemplates().organization_edit, "__organization_id__", organizationId);
}

export function organizationInvoiceUrl(organizationId: string | number, invoiceNumber: string): string {
  return fillUrlTemplate(
    fillUrlTemplate(siteUrlTemplates().organization_invoice, "__organization_id__", organizationId),
    "__invoice_number__",
    invoiceNumber,
  );
}

export function membershipRequestDetailUrl(requestId: string | number): string {
  return fillUrlTemplate(siteUrlTemplates().membership_request_detail, "__request_id__", requestId);
}

export function groupDetailUrl(groupName: string): string {
  return fillUrlTemplate(siteUrlTemplates().group_detail, "__group_name__", groupName);
}

export function electionDetailUrl(electionId: string | number): string {
  return fillUrlTemplate(siteUrlTemplates().election_detail, "__election_id__", electionId);
}

export function electionAlgorithmUrl(version: string): string {
  return fillUrlTemplate(siteUrlTemplates().election_algorithm, "__version__", version);
}

export function emailTemplateContentUrl(templateId: number): string {
  return fillUrlTemplate(siteUrlTemplates().email_template_content, "__template_id__", templateId);
}

export function siteLogoUrl(): string {
  return siteUrlTemplates().logo;
}
