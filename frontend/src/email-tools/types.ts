import { readDatasetString } from "../shared/dataset";
import { getJson } from "../shared/http";
import { normalizeServerForm, type ServerForm, type ServerFormApiPayload, type ServerFormField } from "../shared/serverForm";

export interface EmailTemplateListItem {
  id: number;
  name: string;
  description: string;
  isLocked: boolean;
}

export interface EmailTemplatesPayload {
  templates: EmailTemplateListItem[];
}

interface EmailTemplatesApiPayload {
  templates: Array<{
    id: number;
    name: string;
    description: string;
    is_locked: boolean;
  }>;
}

export interface EmailTemplatesBootstrap {
  apiUrl: string;
  createUrl: string;
  editUrlTemplate: string;
  deleteUrlTemplate: string;
}

export type EmailTemplateEditorField = ServerFormField<"text" | "textarea" | "select">;

export interface ComposeTemplateOption {
  id: number;
  name: string;
}

export interface ComposeVariable {
  name: string;
  example: string;
}

export interface ComposeFieldSpec {
  id: string;
  name: string;
  cssClass: string;
  attrs: Record<string, string>;
  errors: string[];
  disabled?: boolean;
  required?: boolean;
}

export interface ComposePreview {
  subject: string;
  html: string;
  text: string;
}

/** Minimal field shape accepted by toComposeFieldSpec. */
interface ComposeFieldInput {
  id: string;
  name: string;
  required: boolean;
  disabled: boolean;
  errors: string[];
  attrs: Record<string, string>;
}

export function toComposeFieldSpec(f: ComposeFieldInput | null | undefined, fallbackName = ""): ComposeFieldSpec {
  if (!f) {
    return { id: fallbackName ? `id_${fallbackName}` : "", name: fallbackName, cssClass: "form-control", attrs: {}, errors: [] };
  }
  const attrs = { ...f.attrs };
  delete attrs.class;
  delete attrs.rows;
  return {
    id: f.id,
    name: f.name,
    cssClass: f.attrs.class || "form-control",
    attrs,
    errors: f.errors,
    disabled: f.disabled,
    required: f.required,
  };
}

export type EmailTemplateEditorTemplateOption = ComposeTemplateOption;

export type EmailTemplateEditorVariable = ComposeVariable;

export interface EmailTemplateEditorPayload {
  mode: "create" | "edit";
  template: {
    id: number;
    name: string;
    description: string;
    isLocked: boolean;
  } | null;
  canEditSystemTemplates: boolean;
  systemTemplateNames: string[];
  form: ServerForm<EmailTemplateEditorField>;
  compose: {
    selectedTemplateId: number | null;
    templateOptions: EmailTemplateEditorTemplateOption[];
    availableVariables: EmailTemplateEditorVariable[];
    preview: {
      subject: string;
      html: string;
      text: string;
    };
  };
}

interface EmailTemplateEditorApiPayload {
  mode: "create" | "edit";
  template: {
    id: number;
    name: string;
    description: string;
    is_locked: boolean;
  } | null;
  can_edit_system_templates: boolean;
  system_template_names: string[];
  form: ServerFormApiPayload<EmailTemplateEditorField>;
  compose: {
    selected_template_id: number | null;
    template_options: EmailTemplateEditorTemplateOption[];
    available_variables: EmailTemplateEditorVariable[];
    preview: {
      subject: string;
      html: string;
      text: string;
    };
  };
}

export interface EmailTemplateEditorBootstrap {
  apiUrl: string;
  listUrl: string;
  editUrlTemplate: string;
  submitUrl: string;
  createUrl: string;
  previewUrl: string;
  deleteUrl: string | null;
}

export interface MailImageItem {
  key: string;
  relativeKey: string;
  url: string;
  sizeBytes: number;
  modifiedAt: string;
  usedBySystemEmail: boolean;
}

export interface MailImagesPayload {
  mailImagesPrefix: string;
  exampleImageUrl: string;
  canEditSystemTemplates: boolean;
  images: MailImageItem[];
}

interface MailImagesApiPayload {
  mail_images_prefix: string;
  example_image_url: string;
  can_edit_system_templates: boolean;
  images: Array<{
    key: string;
    relative_key: string;
    url: string;
    size_bytes: number;
    modified_at: string;
    used_by_system_email: boolean;
  }>;
}

export interface MailImagesBootstrap {
  apiUrl: string;
  uploadUrl: string;
  deleteUrl: string;
}

export type SendMailField = ServerFormField<
  "hidden" | "text" | "textarea" | "select" | "select-multiple" | "file",
  string | string[]
>;

export type SendMailTemplateOption = ComposeTemplateOption;

export type SendMailRecipientVariable = ComposeVariable;

// A file already stored server-side; the token is posted back so it survives re-renders.
export interface SendMailAttachment {
  token: string;
  name: string;
  size: number;
}

/** A recipient the list named that cannot be mailed: a CSV row, or a username. */
export interface LeftOutRecipient {
  row: number | null;
  username: string | null;
  address: string;
}

/** An address listed more than once, each listing getting its own email; `rows` only for a CSV. */
export interface DuplicateAddress {
  address: string;
  rows: number[];
  count: number;
}

export interface ListedRecipient {
  email: string;
  name: string;
  username: string;
}

export interface SendMailRecipientPreview {
  variables: SendMailRecipientVariable[];
  recipientCount: number;
  firstContext: Record<string, string>;
  leftOut: LeftOutRecipient[];
  duplicates: DuplicateAddress[];
  recipients: ListedRecipient[];
}

export interface SendMailRecipientPreviewApiPayload {
  variables: SendMailRecipientVariable[];
  recipient_count: number;
  first_context: Record<string, string>;
  left_out: LeftOutRecipient[];
  duplicates: DuplicateAddress[];
  recipients: ListedRecipient[];
}

export interface TemplateMistake {
  part: "subject" | "html" | "text" | null;
  line: number | null;
  message: string;
  // Only for a tag that is never closed.
  tag: string | null;
  end_tag: string | null;
}

/** What the preview endpoint finds wrong with a message for the loaded recipients. */
export interface EmailCheck {
  errors: TemplateMistake[];
  unknown_variables: Array<{ name: string; suggestion: string | null }>;
  empty_variables: Array<{ name: string; count: number }>;
}

/** Who relies on a template, for the question asked before it is overwritten. */
export interface TemplateUses {
  protected: boolean;
  can_change: boolean;
  membership_types: string[];
  purpose: "approved" | "renewal_approved" | "rejected" | "rfi" | null;
}

/**
 * Why part of the query-string prefill could not be applied. `recipients` and `attachments`
 * carry the server's message as their value.
 */
export interface SendMailLoadError {
  code: "template_not_found" | "invalid_manual_recipients" | "recipients" | "attachments";
  value: string;
}

export function sendMailLoadErrorMessage(error: SendMailLoadError): string {
  switch (error.code) {
    case "template_not_found":
      return `Email template not found: "${error.value}".`;
    case "invalid_manual_recipients":
      return `Invalid manual recipient list: ${error.value}`;
    default:
      return error.value;
  }
}

export interface SendMailPayload {
  loadErrors: SendMailLoadError[];
  selectedRecipientMode: string;
  actionStatus: string;
  hasSavedCsvRecipients: boolean;
  confirmRecipientThreshold: number;
  templates: SendMailTemplateOption[];
  form: ServerForm<SendMailField>;
  recipientPreview: SendMailRecipientPreview;
  compose: {
    selectedTemplateId: number | null;
    preview: {
      subject: string;
      html: string;
      text: string;
    };
    check: EmailCheck | null;
  };
  attachments: SendMailAttachment[];
}

interface SendMailApiPayload {
  load_errors: SendMailLoadError[];
  selected_recipient_mode: string;
  action_status: string;
  has_saved_csv_recipients: boolean;
  confirm_recipient_threshold: number;
  templates: SendMailTemplateOption[];
  form: ServerFormApiPayload<SendMailField>;
  recipient_preview: SendMailRecipientPreviewApiPayload;
  compose: {
    selected_template_id: number | null;
    preview: {
      subject: string;
      html: string;
      text: string;
    };
    check: EmailCheck | null;
  };
  attachments: SendMailAttachment[];
}

export interface SendMailBootstrap {
  detailUrl: string;
  recipientsUrl: string;
  sendUrl: string;
  previewUrl: string;
  templateSaveUrlTemplate: string;
  templateSaveAsUrl: string;
  attachmentsUploadUrl: string;
  mailProgressApiUrl: string;
  mailProgressAckApiUrl: string;
  membershipRequestsUrl: string;
}

// The membership request a sent email was noted on; `target` is a username or an organization's name.
export interface SendMailMembershipRequest {
  id: number;
  status: string;
  target: string;
}

function normalizeEmailTemplatesPayload(payload: EmailTemplatesApiPayload): EmailTemplatesPayload {
  return {
    templates: payload.templates.map((template) => ({
      id: template.id,
      name: template.name,
      description: template.description,
      isLocked: template.is_locked,
    })),
  };
}

function normalizeEmailTemplateEditorPayload(payload: EmailTemplateEditorApiPayload): EmailTemplateEditorPayload {
  return {
    mode: payload.mode,
    template: payload.template === null ? null : {
      id: payload.template.id,
      name: payload.template.name,
      description: payload.template.description,
      isLocked: payload.template.is_locked,
    },
    canEditSystemTemplates: payload.can_edit_system_templates,
    systemTemplateNames: payload.system_template_names,
    form: normalizeServerForm(payload.form),
    compose: {
      selectedTemplateId: payload.compose.selected_template_id,
      templateOptions: payload.compose.template_options,
      availableVariables: payload.compose.available_variables,
      preview: payload.compose.preview,
    },
  };
}

function normalizeMailImagesPayload(payload: MailImagesApiPayload): MailImagesPayload {
  return {
    mailImagesPrefix: payload.mail_images_prefix,
    exampleImageUrl: payload.example_image_url,
    canEditSystemTemplates: payload.can_edit_system_templates,
    images: payload.images.map((image) => ({
      key: image.key,
      relativeKey: image.relative_key,
      url: image.url,
      sizeBytes: image.size_bytes,
      modifiedAt: image.modified_at,
      usedBySystemEmail: image.used_by_system_email,
    })),
  };
}

export function normalizeRecipientPreview(preview: SendMailRecipientPreviewApiPayload): SendMailRecipientPreview {
  return {
    variables: preview.variables,
    recipientCount: preview.recipient_count,
    firstContext: preview.first_context,
    leftOut: preview.left_out,
    duplicates: preview.duplicates,
    recipients: preview.recipients,
  };
}

function normalizeSendMailPayload(payload: SendMailApiPayload): SendMailPayload {
  return {
    loadErrors: payload.load_errors,
    selectedRecipientMode: payload.selected_recipient_mode,
    actionStatus: payload.action_status,
    hasSavedCsvRecipients: payload.has_saved_csv_recipients,
    confirmRecipientThreshold: payload.confirm_recipient_threshold,
    templates: payload.templates,
    form: normalizeServerForm(payload.form),
    recipientPreview: normalizeRecipientPreview(payload.recipient_preview),
    compose: {
      selectedTemplateId: payload.compose.selected_template_id,
      preview: payload.compose.preview,
      check: payload.compose.check,
    },
    attachments: payload.attachments,
  };
}

export async function fetchEmailTemplatesPayload(apiUrl: string): Promise<EmailTemplatesPayload> {
  return normalizeEmailTemplatesPayload(await getJson<EmailTemplatesApiPayload>(apiUrl));
}

export async function fetchMailImagesPayload(apiUrl: string): Promise<MailImagesPayload> {
  return normalizeMailImagesPayload(await getJson<MailImagesApiPayload>(apiUrl));
}

export async function fetchEmailTemplateEditorPayload(apiUrl: string): Promise<EmailTemplateEditorPayload> {
  return normalizeEmailTemplateEditorPayload(await getJson<EmailTemplateEditorApiPayload>(apiUrl));
}

// The query string carries the prefill (template, recipients, attachments) the API applies.
export async function fetchSendMailPayload(detailUrl: string, search: string): Promise<SendMailPayload> {
  return normalizeSendMailPayload(await getJson<SendMailApiPayload>(`${detailUrl}${search}`));
}

export function readEmailTemplatesBootstrap(root: HTMLElement): EmailTemplatesBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.emailTemplatesApiUrl);
  const createUrl = readDatasetString(root.dataset.emailTemplateCreateUrl);
  const editUrlTemplate = readDatasetString(root.dataset.emailTemplateEditUrlTemplate);
  const deleteUrlTemplate = readDatasetString(root.dataset.emailTemplateDeleteUrlTemplate);

  if (!apiUrl || !createUrl || !editUrlTemplate || !deleteUrlTemplate) {
    return null;
  }

  return {
    apiUrl,
    createUrl,
    editUrlTemplate,
    deleteUrlTemplate,
  };
}

export function readEmailTemplateEditorBootstrap(root: HTMLElement): EmailTemplateEditorBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.emailTemplateEditorApiUrl);
  const listUrl = readDatasetString(root.dataset.emailTemplateListUrl);
  const editUrlTemplate = readDatasetString(root.dataset.emailTemplateEditUrlTemplate);
  const submitUrl = readDatasetString(root.dataset.emailTemplateSubmitUrl);
  const createUrl = readDatasetString(root.dataset.emailTemplateCreateUrl);
  const previewUrl = readDatasetString(root.dataset.emailTemplatePreviewUrl);
  const deleteUrlRaw = readDatasetString(root.dataset.emailTemplateDeleteUrl);

  if (!apiUrl || !listUrl || !editUrlTemplate || !submitUrl || !createUrl || !previewUrl) {
    return null;
  }

  return {
    apiUrl,
    listUrl,
    editUrlTemplate,
    submitUrl,
    createUrl,
    previewUrl,
    deleteUrl: deleteUrlRaw || null,
  };
}

export function readMailImagesBootstrap(root: HTMLElement): MailImagesBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.mailImagesApiUrl);
  const uploadUrl = readDatasetString(root.dataset.mailImagesUploadUrl);
  const deleteUrl = readDatasetString(root.dataset.mailImagesDeleteUrl);

  if (!apiUrl || !uploadUrl || !deleteUrl) {
    return null;
  }

  return {
    apiUrl,
    uploadUrl,
    deleteUrl,
  };
}

export function readSendMailBootstrap(root: HTMLElement): SendMailBootstrap | null {
  const detailUrl = readDatasetString(root.dataset.sendMailDetailUrl);
  const recipientsUrl = readDatasetString(root.dataset.sendMailRecipientsUrl);
  const sendUrl = readDatasetString(root.dataset.sendMailSendUrl);
  const previewUrl = readDatasetString(root.dataset.sendMailPreviewUrl);
  const templateSaveUrlTemplate = readDatasetString(root.dataset.sendMailTemplateSaveUrlTemplate);
  const templateSaveAsUrl = readDatasetString(root.dataset.sendMailTemplateSaveAsUrl);
  const attachmentsUploadUrl = readDatasetString(root.dataset.sendMailAttachmentsUploadUrl);
  const mailProgressApiUrl = readDatasetString(root.dataset.sendMailProgressApiUrl);
  const mailProgressAckApiUrl = readDatasetString(root.dataset.sendMailProgressAckApiUrl);
  const membershipRequestsUrl = readDatasetString(root.dataset.sendMailMembershipRequestsUrl);

  if (!detailUrl || !recipientsUrl || !sendUrl || !previewUrl || !templateSaveUrlTemplate || !templateSaveAsUrl || !attachmentsUploadUrl) {
    return null;
  }

  return {
    detailUrl,
    recipientsUrl,
    sendUrl,
    previewUrl,
    templateSaveUrlTemplate,
    templateSaveAsUrl,
    attachmentsUploadUrl,
    mailProgressApiUrl,
    mailProgressAckApiUrl,
    membershipRequestsUrl,
  };
}
