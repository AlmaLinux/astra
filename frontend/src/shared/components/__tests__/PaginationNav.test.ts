import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import PaginationNav from "../PaginationNav.vue";

function pageLabels(wrapper: ReturnType<typeof mount>): string[] {
  return wrapper.findAll(".page-item").map((item) => item.text());
}

describe("PaginationNav", () => {
  it("derives the range and a windowed pager from the page position", async () => {
    const wrapper = mount(PaginationNav, {
      props: {
        pagination: { count: 365, page: 7, num_pages: 13, page_size: 30 },
        buildPageHref: (pageNumber: number) => `?page=${pageNumber}`,
        ariaLabel: "Groups pagination",
      },
    });

    expect(wrapper.text()).toContain("Showing 181-210 of 365");
    expect(wrapper.get("ul").attributes("aria-label")).toBe("Groups pagination");
    expect(pageLabels(wrapper)).toEqual(["«", "1", "…", "5", "6", "7", "8", "9", "…", "13", "»"]);
    expect(wrapper.get(".page-item.active").text()).toBe("7");

    await wrapper.get('a[aria-label="Next"]').trigger("click");
    await wrapper.get('a[aria-label="Previous"]').trigger("click");
    expect(wrapper.emitted("page-change")).toEqual([[8], [6]]);
  });

  it("goes to the page whose number is clicked, staying put for the current one", async () => {
    const wrapper = mount(PaginationNav, {
      props: {
        pagination: { count: 365, page: 7, num_pages: 13, page_size: 30 },
        buildPageHref: (pageNumber: number) => `?page=${pageNumber}`,
      },
    });
    const number = (label: string) => wrapper.findAll("a.page-link").find((link) => link.text() === label)!;

    for (const label of ["1", "7", "9", "13"]) {
      await number(label).trigger("click");
    }

    expect(number("13").attributes("href")).toBe("?page=13");
    expect(wrapper.emitted("page-change")).toEqual([[1], [9], [13]]);
  });

  it("caps the range at the count and disables the edges", async () => {
    const wrapper = mount(PaginationNav, {
      props: {
        pagination: { count: 65, page: 3, num_pages: 3, page_size: 28 },
        buildPageHref: (pageNumber: number) => `?page=${pageNumber}`,
      },
    });

    expect(wrapper.text()).toContain("Showing 57-65 of 65");
    expect(pageLabels(wrapper)).toEqual(["«", "1", "2", "3", "»"]);

    await wrapper.get('a[aria-label="Next"]').trigger("click");
    expect(wrapper.emitted("page-change")).toBeUndefined();
  });
});
