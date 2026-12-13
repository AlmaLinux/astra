import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionsPage from "../ElectionsPage.vue";
import type { ElectionsBootstrap } from "../types";

function flushPromises(): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}

const bootstrap: ElectionsBootstrap = {
  apiUrl: "/api/v1/elections",
  editUrlTemplate: "/elections/__election_id__/edit/",
};

describe("ElectionsPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads and renders open and past elections in separate sections", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          items: [
            {
              id: 1,
              name: "Board election",
              description: "Foundation board",
              status: "open",
              start_datetime: "2026-04-01T10:00:00+00:00",
              end_datetime: "2026-04-10T10:00:00+00:00",
            },
            {
              id: 2,
              name: "Past election",
              description: "Already counted",
              status: "tallied",
              start_datetime: "2026-03-01T10:00:00+00:00",
              end_datetime: "2026-03-05T10:00:00+00:00",
            },
          ],
          pagination: {
            count: 2,
            page: 1,
            num_pages: 1,
            page_size: 30,
          },
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.text()).toContain("Open elections");
    expect(wrapper.text()).toContain("Past elections");
    expect(wrapper.text()).toContain("Board election");
    expect(wrapper.text()).toContain("Past election");
    expect(wrapper.find('a[href="/elections/1/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/elections/2/"]').exists()).toBe(true);
    expect(wrapper.find(".list-group").exists()).toBe(true);
    expect(wrapper.findAll(".list-group-item")).toHaveLength(2);
    expect(wrapper.find("table").exists()).toBe(false);
    expect(wrapper.find('[title="Show or hide past elections"]').exists()).toBe(true);
  });

  // The API lists drafts to election managers only.
  it("links draft elections to edit and labels their status", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            items: [
              {
                id: 9,
                name: "Draft election",
                description: "",
                status: "draft",
                start_datetime: "2026-04-01T10:00:00+00:00",
                end_datetime: "2026-04-10T10:00:00+00:00",
              },
            ],
            pagination: {
              count: 1,
              page: 1,
              num_pages: 1,
              page_size: 30,
            },
          }),
        ),
      ),
    );

    const wrapper = mount(ElectionsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find('a[href="/elections/9/edit/"]').exists()).toBe(true);
    expect(wrapper.get(".badge").text()).toBe("Draft");
  });

  it("renders pagination and loads the chosen page", async () => {
    window.history.replaceState(null, "", "/elections/");
    const pageItem = (id: number) => ({
      id,
      name: `Election ${id}`,
      description: "",
      status: "tallied",
      start_datetime: "2025-04-01T10:00:00+00:00",
      end_datetime: "2025-04-10T10:00:00+00:00",
    });
    const paginationFor = (page: number) => ({
      count: 31,
      page,
      num_pages: 2,
      page_size: 30,
    });
    const fetchMock = vi.fn(async (url: string) => {
      const page = url.includes("page=2") ? 2 : 1;
      return new Response(
        JSON.stringify({
          items: [pageItem(page === 1 ? 1 : 31)],
          pagination: paginationFor(page),
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    const nextLink = wrapper.get('.pagination a[aria-label="Next"]');
    expect(nextLink.attributes("href")).toBe("/elections/?page=2");

    await nextLink.trigger("click");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenLastCalledWith("/api/v1/elections?page=2", expect.anything());
    expect(wrapper.text()).toContain("Election 31");
    expect(window.location.search).toBe("?page=2");
  });
});