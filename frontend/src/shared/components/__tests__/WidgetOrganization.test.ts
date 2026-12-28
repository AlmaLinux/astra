import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import WidgetOrganization from "../WidgetOrganization.vue";

const organization = {
  name: "Acme",
  status: "active",
  detailUrl: "/organization/7/",
  logoUrl: "/logos/acme.png",
  linkToDetail: true,
  memberships: [],
};

describe("WidgetOrganization", () => {
  it.each(["/logos/acme.png", ""])("links nowhere for a viewer who may not open the organization (logo '%s')", (logoUrl) => {
    const wrapper = mount(WidgetOrganization, { props: { ...organization, logoUrl, linkToDetail: false } });

    expect(wrapper.text()).toContain("Acme");
    expect(wrapper.find("a").exists()).toBe(false);
    expect(wrapper.find('img[alt="Acme logo"]').exists()).toBe(logoUrl !== "");
  });

  it("marks an unclaimed organization", () => {
    expect(mount(WidgetOrganization, { props: organization }).text()).not.toContain("Unclaimed");
    expect(mount(WidgetOrganization, { props: { ...organization, status: "unclaimed" } }).text()).toContain("Unclaimed");
  });
});
