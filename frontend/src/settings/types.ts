import type { ChatDefaults } from "../shared/chatListCodec";
import { readDatasetString } from "../shared/dataset";
import { getJson } from "../shared/http";
import { readJsonScript } from "../shared/jsonScript";
import { normalizeServerForm, type ServerForm, type ServerFormApiPayload, type ServerFormField } from "../shared/serverForm";

type SettingsWidget = "hidden" | "password" | "email" | "textarea" | "select" | "checkbox" | "file" | "text";

export const settingsTabLabels: Record<string, string> = {
  profile: "Profile",
  emails: "Emails",
  socials: "Socials",
  keys: "SSH & GPG keys",
  security: "Security",
  privacy: "Privacy",
  agreements: "Agreements",
  membership: "Membership",
};

// `saved`: the value the server holds, stamped by useSettingsSection.
export type SettingsField = ServerFormField<SettingsWidget> & { saved?: string };

// `refusedLines`: by list field, which lines of its value the last save was refused for.
export type SettingsForm = ServerForm<SettingsField> & { refusedLines?: Record<string, number[]> };

export interface SettingsRouteConfig {
  profileUrl: string;
  emailsUrl: string;
  socialsUrl: string;
  keysUrl: string;
  securityUrl: string;
  privacyUrl: string;
  membershipUrl: string;
  agreementsUrl: string;
  userProfileUrl: string;
  agreementDetailUrlTemplate: string;
  // /api/v1/ endpoints the settings forms submit to.
  profileSubmitUrl: string;
  emailsSubmitUrl: string;
  socialsSubmitUrl: string;
  keysSubmitUrl: string;
  passwordSubmitUrl: string;
  privacySubmitUrl: string;
  agreementSignUrl: string;
  otpAddUrl: string;
  otpConfirmUrl: string;
  otpEnableUrl: string;
  otpDisableUrl: string;
  otpDeleteUrl: string;
  otpRenameUrl: string;
  avatarUploadUrl: string;
  avatarDeleteUrl: string;
  accountDeletionSubmitUrl: string;
  accountDeletionCancelUrl: string;
  membershipTerminateUrlTemplate: string;
}

/** Response of the profile/emails/socials/keys/privacy save endpoints. */
export interface SettingsSaveResult {
  changed: boolean;
  // Form fields FreeIPA refused to store.
  skipped_fields: string[];
  validation_sent?: boolean;
}

/** Response of the OTP add endpoint: how to load the new token into an app. The server keeps the secret for the confirm endpoint. */
export interface SettingsOtpEnrollment {
  otp_uri: string;
  otp_qr_png_b64: string;
}

export interface SettingsPayload {
  activeTab: string;
  tabs: string[];
  profile: {
    form: SettingsForm;
    avatarUrl: string;
    avatarProvider: string;
    avatarIsPrivate: boolean;
    highlight: string;
    username: string;
    fullName: string;
  };
  socials: {
    form: SettingsForm;
    chatDefaults: ChatDefaults;
  };
  emails: {
    form: SettingsForm;
    emailIsBlacklisted: boolean;
    // Addresses still waiting for their validation link; `current` is the one in use meanwhile.
    pending: Array<{ attr: string; address: string; current: string }>;
  };
  keys: {
    form: SettingsForm;
  };
  security: {
    usingOtp: boolean;
    password: { form: SettingsForm };
    otpAdd: { form: SettingsForm };
    otpConfirm: { form: SettingsForm };
    // Password (and OTP) the enable, disable and delete actions ask for again.
    otpTokenAction: { form: SettingsForm };
    otpTokens: Array<{ description: string; uniqueId: string; disabled: boolean }>;
  };
  privacy: {
    form: SettingsForm;
    accountDeletionForm: SettingsForm | null;
    activeDeletionRequest: { status: string } | null;
    privacyWarnings: string[];
    reasonRetentionDays: number;
  };
  agreements?: {
    agreement: {
      cn: string;
      descriptionHtml: string;
      groups: string[];
      // Those of `groups` that have a page.
      fasGroups: string[];
      signed: boolean;
      required: boolean;
    } | null;
    agreements: Array<{ cn: string; groups: string[]; fasGroups: string[]; signed: boolean; required: boolean }>;
  };
  membership: {
    reasonRetentionDays: number;
    activeMemberships: Array<{
      membershipTypeCode: string;
      membershipTypeName: string;
      createdAt: string;
      expiresAt: string;
      terminationForm: SettingsForm;
    }>;
    history: Array<{
      membershipTypeName: string;
      createdAt: string;
      action: string;
      endedByMember: boolean;
      hasRequest: boolean;
    }>;
  };
}

export interface SettingsBootstrap {
  apiUrl: string;
  routeConfig: SettingsRouteConfig;
}

export interface SettingsEmailValidationPayload {
  email: string;
  emailType: "primary" | "bugzilla";
}

export interface SettingsEmailValidationBootstrap {
  detailUrl: string;
  submitUrl: string;
  routeConfig: SettingsRouteConfig;
}

type SettingsFormApiPayload = ServerFormApiPayload<ServerFormField<SettingsWidget, string | string[]>>;

// Multi-value fields arrive as lists and are edited one value per textarea line.
function normalizeForm(payload: SettingsFormApiPayload): SettingsForm {
  return normalizeServerForm(payload, (field) => ({
    ...field,
    value: Array.isArray(field.value) ? field.value.join("\n") : field.value,
  }));
}

/** The settings API response as core.views_settings builds it (snake_case only). */
interface SettingsApiPayload {
  active_tab: string;
  tabs: string[];
  profile: {
    form: SettingsFormApiPayload;
    avatar_url: string;
    avatar_provider: string;
    avatar_is_private: boolean;
    highlight: string;
    username: string;
    full_name: string;
  };
  socials: {
    form: SettingsFormApiPayload;
    chat_defaults: {
      mattermost_server: string;
      mattermost_team: string;
      irc_server: string;
      matrix_server: string;
    };
  };
  emails: {
    form: SettingsFormApiPayload;
    email_is_blacklisted: boolean;
    pending: Array<{ attr: string; address: string }>;
  };
  keys: { form: SettingsFormApiPayload };
  security: {
    using_otp: boolean;
    password: { form: SettingsFormApiPayload };
    otp_add: { form: SettingsFormApiPayload };
    otp_confirm: { form: SettingsFormApiPayload };
    otp_token_action: { form: SettingsFormApiPayload };
    otp_tokens: Array<{ description: string; unique_id: string; disabled: boolean }>;
  };
  privacy: {
    form: SettingsFormApiPayload;
    account_deletion_form: SettingsFormApiPayload | null;
    active_deletion_request: { status: string } | null;
    privacy_warnings: string[];
    reason_retention_days: number;
  };
  // Absent when the viewer has no agreements tab.
  agreements?: {
    agreement: {
      cn: string;
      description_html: string;
      groups: string[];
      fas_groups: string[];
      signed: boolean;
      required: boolean;
    } | null;
    agreements: Array<{ cn: string; groups: string[]; fas_groups: string[]; signed: boolean; required: boolean }>;
  };
  membership: {
    reason_retention_days: number;
    active_memberships: Array<{
      membership_type_code: string;
      membership_type_name: string;
      created_at: string;
      expires_at: string;
      termination_form: SettingsFormApiPayload;
    }>;
    history: Array<{ membership_type_name: string; created_at: string; action: string; ended_by_member: boolean; has_request: boolean }>;
  };
}

function normalizeEmails(payload: SettingsApiPayload["emails"]): SettingsPayload["emails"] {
  const form = normalizeForm(payload.form);
  return {
    form,
    emailIsBlacklisted: Boolean(payload.email_is_blacklisted),
    // Read now: the form's values change as the user types.
    pending: payload.pending.map(({ attr, address }) => ({
      attr,
      address,
      current: form.fields.find((field) => field.name === attr)?.value ?? "",
    })),
  };
}

function normalizePayload(payload: SettingsApiPayload): SettingsPayload {
  const chatDefaults = payload.socials.chat_defaults;
  return {
    activeTab: payload.active_tab,
    tabs: payload.tabs,
    profile: {
      form: normalizeForm(payload.profile.form),
      avatarUrl: payload.profile.avatar_url || "",
      avatarProvider: payload.profile.avatar_provider || "",
      avatarIsPrivate: payload.profile.avatar_is_private,
      highlight: payload.profile.highlight || "",
      username: payload.profile.username,
      fullName: payload.profile.full_name,
    },
    emails: normalizeEmails(payload.emails),
    socials: {
      form: normalizeForm(payload.socials.form),
      chatDefaults: {
        mattermostServer: chatDefaults.mattermost_server || "",
        mattermostTeam: chatDefaults.mattermost_team || "",
        ircServer: chatDefaults.irc_server || "",
        matrixServer: chatDefaults.matrix_server || "",
      },
    },
    keys: { form: normalizeForm(payload.keys.form) },
    security: {
      usingOtp: Boolean(payload.security.using_otp),
      password: { form: normalizeForm(payload.security.password.form) },
      otpAdd: { form: normalizeForm(payload.security.otp_add.form) },
      otpConfirm: { form: normalizeForm(payload.security.otp_confirm.form) },
      otpTokenAction: { form: normalizeForm(payload.security.otp_token_action.form) },
      otpTokens: (payload.security.otp_tokens || []).map((token) => ({
        description: token.description || "",
        uniqueId: token.unique_id || "",
        disabled: Boolean(token.disabled),
      })),
    },
    privacy: {
      form: normalizeForm(payload.privacy.form),
      accountDeletionForm: payload.privacy.account_deletion_form ? normalizeForm(payload.privacy.account_deletion_form) : null,
      activeDeletionRequest: payload.privacy.active_deletion_request
        ? { status: payload.privacy.active_deletion_request.status }
        : null,
      privacyWarnings: payload.privacy.privacy_warnings || [],
      reasonRetentionDays: payload.privacy.reason_retention_days,
    },
    agreements: payload.agreements
      ? {
          agreement: payload.agreements.agreement
            ? {
                cn: payload.agreements.agreement.cn,
                descriptionHtml: payload.agreements.agreement.description_html,
                groups: payload.agreements.agreement.groups || [],
                fasGroups: payload.agreements.agreement.fas_groups || [],
                signed: Boolean(payload.agreements.agreement.signed),
                required: Boolean(payload.agreements.agreement.required),
              }
            : null,
          agreements: (payload.agreements.agreements || []).map((agreement) => ({
            cn: agreement.cn,
            groups: agreement.groups || [],
            fasGroups: agreement.fas_groups || [],
            signed: Boolean(agreement.signed),
            required: Boolean(agreement.required),
          })),
        }
      : undefined,
    membership: {
      reasonRetentionDays: payload.membership.reason_retention_days,
      activeMemberships: (payload.membership.active_memberships || []).map((membership) => ({
        membershipTypeCode: membership.membership_type_code,
        membershipTypeName: membership.membership_type_name,
        createdAt: membership.created_at,
        expiresAt: membership.expires_at,
        terminationForm: normalizeForm(membership.termination_form),
      })),
      history: (payload.membership.history || []).map((entry) => ({
        membershipTypeName: entry.membership_type_name,
        createdAt: entry.created_at,
        action: entry.action,
        endedByMember: entry.ended_by_member,
        hasRequest: entry.has_request,
      })),
    },
  };
}

/** The email-validation API response (core.views_settings.email_validation). */
interface SettingsEmailValidationApiPayload {
  email?: string;
  email_type?: string;
}

function normalizeSettingsEmailValidationPayload(payload: SettingsEmailValidationApiPayload): SettingsEmailValidationPayload {
  return {
    email: String(payload.email || ""),
    emailType: payload.email_type === "bugzilla" ? "bugzilla" : "primary",
  };
}

/** `_build_settings_route_config` (core.views_settings._helpers), as the shell pages embed it. */
interface SettingsRouteConfigPayload {
  profile_url: string;
  emails_url: string;
  socials_url: string;
  keys_url: string;
  security_url: string;
  privacy_url: string;
  membership_url: string;
  agreements_url: string;
  user_profile_url: string;
  agreement_detail_url_template: string;
  profile_submit_url: string;
  emails_submit_url: string;
  socials_submit_url: string;
  keys_submit_url: string;
  password_submit_url: string;
  privacy_submit_url: string;
  agreement_sign_url: string;
  otp_add_url: string;
  otp_confirm_url: string;
  otp_enable_url: string;
  otp_disable_url: string;
  otp_delete_url: string;
  otp_rename_url: string;
  avatar_upload_url: string;
  avatar_delete_url: string;
  account_deletion_submit_url: string;
  account_deletion_cancel_url: string;
  membership_terminate_url_template: string;
}

function normalizeRouteConfig(payload: SettingsRouteConfigPayload): SettingsRouteConfig {
  return {
    profileUrl: payload.profile_url,
    emailsUrl: payload.emails_url,
    socialsUrl: payload.socials_url,
    keysUrl: payload.keys_url,
    securityUrl: payload.security_url,
    privacyUrl: payload.privacy_url,
    membershipUrl: payload.membership_url,
    agreementsUrl: payload.agreements_url,
    userProfileUrl: payload.user_profile_url,
    agreementDetailUrlTemplate: payload.agreement_detail_url_template,
    profileSubmitUrl: payload.profile_submit_url,
    emailsSubmitUrl: payload.emails_submit_url,
    socialsSubmitUrl: payload.socials_submit_url,
    keysSubmitUrl: payload.keys_submit_url,
    passwordSubmitUrl: payload.password_submit_url,
    privacySubmitUrl: payload.privacy_submit_url,
    agreementSignUrl: payload.agreement_sign_url,
    otpAddUrl: payload.otp_add_url,
    otpConfirmUrl: payload.otp_confirm_url,
    otpEnableUrl: payload.otp_enable_url,
    otpDisableUrl: payload.otp_disable_url,
    otpDeleteUrl: payload.otp_delete_url,
    otpRenameUrl: payload.otp_rename_url,
    avatarUploadUrl: payload.avatar_upload_url,
    avatarDeleteUrl: payload.avatar_delete_url,
    accountDeletionSubmitUrl: payload.account_deletion_submit_url,
    accountDeletionCancelUrl: payload.account_deletion_cancel_url,
    membershipTerminateUrlTemplate: payload.membership_terminate_url_template,
  };
}

export async function fetchSettingsPayload(apiUrl: string): Promise<SettingsPayload> {
  return normalizePayload(await getJson<SettingsApiPayload>(apiUrl));
}

export async function fetchSettingsEmailValidationPayload(detailUrl: string, token: string): Promise<SettingsEmailValidationPayload> {
  return normalizeSettingsEmailValidationPayload(
    await getJson<SettingsEmailValidationApiPayload>(`${detailUrl}?${new URLSearchParams({ token })}`),
  );
}

export function readSettingsBootstrap(root: HTMLElement): SettingsBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.settingsApiUrl);
  const routeConfigRaw = readJsonScript<SettingsRouteConfigPayload>(root, "#settings-route-config");
  if (!apiUrl || routeConfigRaw === null) {
    return null;
  }
  return {
    apiUrl,
    routeConfig: normalizeRouteConfig(routeConfigRaw),
  };
}

export function readSettingsEmailValidationBootstrap(root: HTMLElement): SettingsEmailValidationBootstrap | null {
  const detailUrl = readDatasetString(root.dataset.settingsEmailValidationDetailUrl);
  const submitUrl = readDatasetString(root.dataset.settingsEmailValidationSubmitUrl);
  const routeConfigRaw = readJsonScript<SettingsRouteConfigPayload>(root, "#settings-email-validation-route-config");
  if (!detailUrl || !submitUrl || routeConfigRaw === null) {
    return null;
  }
  return {
    detailUrl,
    submitUrl,
    routeConfig: normalizeRouteConfig(routeConfigRaw),
  };
}