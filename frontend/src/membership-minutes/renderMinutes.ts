// ---------------------------------------------------------------------------
// Minutes template.
//
// This file owns ALL wording and formatting of the generated minutes. Tweak the
// strings / structure here to change how the minutes read; nothing else needs to
// change. The output is real HTML (nested <ul> lists + links) so it can be
// pasted straight into Google Docs with formatting preserved.
// ---------------------------------------------------------------------------

import { formatUtcDate } from "../shared/dateFormatting";
import { escapeHtml } from "../shared/html";
import { fillUrlTemplate } from "../shared/urlTemplates";
import type { MinutesCategory, MinutesData, MinutesRequestRecord } from "./types";

interface SectionConfig {
  heading: string;
  // Whether to append the membership type name in parentheses after each request
  // (used for sponsor tiers, e.g. "(Gold Sponsor)").
  showTypeName: boolean;
}

const SECTION_CONFIG: Partial<Record<string, SectionConfig>> = {
  individual: {
    heading:
      "Review existing individual applicants, address any concerns, and vote to approve any unanimous selections.",
    showTypeName: false,
  },
  mirror: {
    heading: "Review & approve existing mirror applications and address any concerns as needed.",
    showTypeName: false,
  },
  sponsorship: {
    heading: "Review pending sponsor applications.",
    showTypeName: true,
  },
};

const SUBSECTION_LABELS = {
  rfi: "Further information requested:",
  declined: "Declined requests:",
  accepted: "Accepted requests:",
} as const;

interface RequestListOptions {
  showTypeName: boolean;
  showReason: boolean;
  requestUrlTemplate: string;
}

function renderRequestItem(
  record: MinutesRequestRecord,
  { showTypeName, showReason, requestUrlTemplate }: RequestListOptions,
): string {
  const href = fillUrlTemplate(requestUrlTemplate, "__request_id__", record.id);
  let content = `<a href="${escapeHtml(href)}">#${record.id}</a>`;
  if (showTypeName && record.membership_type_name) {
    content += ` (${escapeHtml(record.membership_type_name)})`;
  }
  const reason = (record.reason ?? "").trim();
  if (showReason && reason) {
    content += `: ${escapeHtml(reason)}`;
  }
  return `<li>${content}</li>`;
}

function renderRequestList(records: MinutesRequestRecord[], options: RequestListOptions): string {
  if (records.length === 0) {
    return "<ul><li>None</li></ul>";
  }
  return `<ul>${records.map((record) => renderRequestItem(record, options)).join("")}</ul>`;
}

function renderSection(category: MinutesCategory, requestUrlTemplate: string): string {
  const config = SECTION_CONFIG[category.code] ?? {
    heading: `Review ${category.code} applications and address any concerns as needed.`,
    showTypeName: true,
  };
  const options = { showTypeName: config.showTypeName, requestUrlTemplate };
  const body =
    `<li>${SUBSECTION_LABELS.rfi}${renderRequestList(category.rfi, { ...options, showReason: true })}</li>` +
    `<li>${SUBSECTION_LABELS.declined}${renderRequestList(category.declined, { ...options, showReason: true })}</li>` +
    `<li>${SUBSECTION_LABELS.accepted}${renderRequestList(category.accepted, { ...options, showReason: false })}</li>`;
  return `<li>${escapeHtml(config.heading)}<ul>${body}</ul></li>`;
}

export function renderMinutesHtml(data: MinutesData, requestUrlTemplate: string): string {
  const { summary } = data;
  const startLabel = formatUtcDate(data.start);
  const endLabel = formatUtcDate(data.end);

  const summarySection =
    `<li>Summary of requests between ${escapeHtml(startLabel)} and ${escapeHtml(endLabel)}:<ul>` +
    `<li>Number of requests received or updated during this period: ${summary.received_or_updated}</li>` +
    `<li>Number of earlier pending requests: ${summary.earlier_pending}</li>` +
    `<li>Outcome of requests:<ul>` +
    `<li>Further information requested: ${summary.rfi}</li>` +
    `<li>Requests declined: ${summary.declined}</li>` +
    `<li>Requests accepted: ${summary.accepted}</li>` +
    `<li>Requests still pending: ${summary.pending}</li>` +
    `</ul></li>` +
    `</ul></li>`;

  const sections = data.categories.map((category) => renderSection(category, requestUrlTemplate)).join("");

  return `<ul>${summarySection}${sections}</ul>`;
}
