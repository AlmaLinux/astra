import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionsPage from "../ElectionsPage.vue";
import type { ElectionsBootstrap } from "../types";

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

  function item(id: number, status: string, endDatetime = "2999-04-10T10:00:00+00:00") {
    return {
      id,
      name: `Election ${id}`,
      description: "",
      status,
      start_datetime: "2026-04-01T10:00:00+00:00",
      end_datetime: endDatetime,
      can_vote: false,
      has_voted: false,
    };
  }

  async function mountList(items: ReturnType<typeof item>[], numPages = 1) {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      items,
      pagination: { count: items.length, page: numPages, num_pages: numPages, page_size: 30 },
    }))));
    const wrapper = mount(ElectionsPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();
    return wrapper;
  }

  const cardTitles = (wrapper: Awaited<ReturnType<typeof mountList>>) =>
    wrapper.findAll(".card-title").map((title) => title.text());

  it("keeps drafts in a card of their own, with their planned start", async () => {
    const wrapper = await mountList([item(1, "open"), item(2, "draft")]);

    expect(cardTitles(wrapper)).toEqual(["Open elections", "Drafts"]);
    const [open, drafts] = wrapper.findAll(".card");
    expect(open.text()).not.toContain("Election 2");
    expect(drafts.text()).toContain("Only election managers see these");
    expect(drafts.text()).toContain("Planned start Apr 1, 2026");
    // The API sends members no drafts.
    expect(cardTitles(await mountList([item(1, "open")]))).toEqual(["Open elections"]);
  });

  it("flags an open election whose end date has passed", async () => {
    const wrapper = await mountList([
      item(1, "open", "2026-04-10T10:00:00+00:00"),
      item(2, "open"),
      item(3, "closed", "2026-04-10T10:00:00+00:00"),
    ]);

    expect(wrapper.findAll(".badge").map((badge) => badge.text())).toEqual(["Past end date", "Open", "Closed"]);
    expect(wrapper.text()).toContain("Apr 1, 2026 to Apr 10, 2026");
  });

  it("gives each date line the viewer's own time as a tooltip", async () => {
    vi.stubEnv("TZ", "Europe/Berlin");
    const wrapper = await mountList([item(1, "open", "2999-01-10T10:00:00+00:00"), item(2, "closed", "2026-04-10T10:00:00+00:00")]);

    const titles = wrapper.findAll(".list-group-item .text-muted.small").map((line) => line.attributes("title"));
    expect(titles).toEqual([
      "11:00 your time (Europe/Berlin)",
      "Start: 12:00 your time (Europe/Berlin)\nEnd: 12:00 your time (Europe/Berlin)",
    ]);
    vi.unstubAllEnvs();
  });

  it("says in the list which open elections the viewer can vote or has voted in", async () => {
    const ahead = "2999-04-10T10:00:00+00:00";
    const past = "2026-04-10T10:00:00+00:00";
    const wrapper = await mountList([
      { ...item(1, "open", ahead), can_vote: true },
      { ...item(2, "open", ahead), can_vote: true, has_voted: true },
      { ...item(3, "open", ahead) },
      { ...item(4, "open", past), can_vote: true, has_voted: true },
    ]);

    const rows = wrapper.findAll(".list-group-item");
    expect(rows.map((row) => row.findAll(".badge").map((badge) => badge.text()))).toEqual([
      ["You can vote"],
      ["You voted"],
      ["Open"],
      // Voting stays open past the end date, and both facts matter then.
      ["Past end date", "You voted"],
    ]);
    expect(rows[0].text()).toContain("Until Apr 10, 2999");
    expect(rows[3].text()).toContain("Apr 1, 2026 to Apr 10, 2026");
  });

  it("keeps the pagination on a page with only open elections", async () => {
    const wrapper = await mountList([item(31, "open")], 2);

    expect(cardTitles(wrapper)).toEqual(["Open elections"]);
    expect(wrapper.find(".pagination").exists()).toBe(true);
  });

  it("says there are no elections in one line, without cards", async () => {
    const wrapper = await mountList([]);

    expect(wrapper.text()).toBe("No elections yet.");
    expect(wrapper.find(".card").exists()).toBe(false);
  });

  it("says once that the list is loading, and once that it failed", async () => {
    let fail: (reason: Error) => void = () => {};
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((_resolve, reject) => {
      fail = reject;
    })));
    const wrapper = mount(ElectionsPage, { props: { bootstrap } });
    await flushPromises();
    expect(wrapper.text()).toBe("Loading elections...");

    fail(new TypeError("network down"));
    await flushPromises();
    await flushPromises();
    expect(wrapper.text()).toBe("Unable to load elections right now.");
    expect(wrapper.get(".alert-danger").text()).toBe("Unable to load elections right now.");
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