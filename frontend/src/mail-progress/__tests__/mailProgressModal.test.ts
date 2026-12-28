import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import MailProgressModal from "../MailProgressModal.vue";
import type { MailProgress } from "../types";

const queuedRun: MailProgress = {
  state: "done",
  total: 10,
  processed: 10,
  emailed: 10,
  skipped: 0,
  failures: 0,
  delivered: 0,
  pending_delivery: 0,
  delivery_failed: 0,
};

function mountModal(progress: MailProgress, finished = progress.state !== "running") {
  return mount(MailProgressModal, {
    props: {
      progress,
      percent: 100,
      finished,
      failed: false,
      runningTitle: "Sending...",
      finishedTitle: "Emails queued",
      description: "Description",
      continueLabel: "Done",
    },
  });
}

describe("MailProgressModal", () => {
  it("calls what is in the mail queue queued, never sent", () => {
    const wrapper = mountModal({ ...queuedRun, pending_delivery: 10 });

    expect(wrapper.get("[data-mail-progress-counts]").text()).toContain("10 of 10 emails queued");
    expect(wrapper.text()).not.toMatch(/\bsent\b/i);
  });

  it("shows delivered, waiting and failed deliveries apart from the queued count, and lets the operator continue", () => {
    const wrapper = mountModal({ ...queuedRun, delivered: 6, pending_delivery: 3, delivery_failed: 1 });

    const delivery = wrapper.get("[data-mail-delivery-counts]").text();
    expect(delivery).toContain("6 delivered");
    expect(delivery).toContain("3 waiting for delivery");
    expect(delivery).toContain("1 delivery failed");
    expect(wrapper.get("[data-mail-delivery-counts] .text-danger").text()).toContain("1 delivery failed");
    expect(wrapper.get("[data-mail-progress-continue]").attributes("disabled")).toBeUndefined();
    expect(wrapper.text()).toContain("Delivery carries on after you continue");
  });

  it.each([
    ["RuntimeError: boom", "Email delivery was stopped after repeated errors (RuntimeError: boom). Some recipients"],
    [undefined, "Email delivery was stopped after repeated errors. Some recipients"],
  ])("warns that a run that gave up (%s) left recipients without email", (failure, sentence) => {
    const wrapper = mountModal({ ...queuedRun, state: "failed", processed: 4, emailed: 4, failure });

    expect(wrapper.get("[role='alert']").text()).toContain(sentence);
  });

  it("reports failed deliveries when none has been delivered or is waiting", () => {
    const wrapper = mountModal({ ...queuedRun, delivery_failed: 10 });

    expect(wrapper.get("[data-mail-delivery-counts]").text()).toBe("10 delivery failed");
  });

  it("shows no delivery line before anything is queued", () => {
    const wrapper = mountModal({ ...queuedRun, state: "running", processed: 2, emailed: 2 });

    expect(wrapper.find("[data-mail-delivery-counts]").exists()).toBe(false);
    expect(wrapper.get("[data-mail-progress-continue]").attributes("disabled")).toBeDefined();
  });
});
