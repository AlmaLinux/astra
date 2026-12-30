import { expect, test } from "../support/test";

import { loginViaForm } from "../support/auth";
import { cardByHeading, expectNoSidewaysScroll } from "../support/ui";

const VIEWER = {
  username: "regular16",
  password: "password",
};

const SPONSOR = {
  username: "regular17",
  password: "password",
};

const GROUPS = {
  alphaShell: "wave5-alpha-shell-group",
  searchHit: "wave5-groups-search-hit-group",
  pageTwo: "wave5-zz-page-two-group",
  detailMemberPagination: "wave5-detail-member-pagination-group",
};

const USERS = {
  detailMemberSearch: "regular60",
  detailMemberPageTwo: "regular59",
};

// As a user, I can browse groups, search, clear search, and paginate.
test("groups-list-search-pagination narrows to a seeded hit and traverses one stable page boundary", async ({ page }) => {
  await loginViaForm(page, VIEWER.username, VIEWER.password);
  const encodedSearchHit = encodeURIComponent(GROUPS.searchHit);
  const filteredResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/groups?q=${encodedSearchHit}`) && response.request().method() === "GET";
  });
  await page.goto(`/groups/?q=${encodedSearchHit}`);
  await expect(page.locator("[data-groups-root]")).toBeVisible();
  await filteredResponse;

  await expect(page.getByRole("textbox", { name: "Search groups" })).toHaveValue(GROUPS.searchHit);
  await expect(page.getByRole("link", { name: GROUPS.searchHit, exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: GROUPS.alphaShell, exact: true })).toHaveCount(0);

  const clearedResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/groups")
      && !response.url().includes("q=")
      && response.request().method() === "GET";
  });
  await page.getByRole("button", { name: "Clear search", exact: true }).click();
  await clearedResponse;

  await expect(page.getByRole("link", { name: GROUPS.alphaShell, exact: true })).toBeVisible();

  const nextPageResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/groups?page=2") && response.request().method() === "GET";
  });
  await page.getByLabel("Next", { exact: true }).click();
  await nextPageResponse;

  await expect(page.getByRole("link", { name: GROUPS.pageTwo, exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/groups\/\?page=2$/);

  const previousPageResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/groups")
      && !response.url().includes("page=2")
      && response.request().method() === "GET";
  });
  await page.getByLabel("Previous", { exact: true }).click();
  await previousPageResponse;

  await expect(page.getByRole("link", { name: GROUPS.alphaShell, exact: true })).toBeVisible();
});

// As a user on a phone, I can read each group as a block, its member count included.
test("groups-list-phone shows each group as a block", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, VIEWER.username, VIEWER.password);
  await page.route(/\/api\/v1\/groups(\?|$)/, async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    json.items[0].description = `https://example.org/${"release-engineering-".repeat(5)}`;
    await route.fulfill({ response, json });
  });
  await page.goto("/groups/");
  const cells = page.locator("tbody tr").first().getByRole("cell");

  await expect(cells.nth(2)).toBeVisible();
  await expectNoSidewaysScroll(page);
  const [name, members] = [(await cells.first().boundingBox())!, (await cells.nth(2).boundingBox())!];
  expect(members.y).toBeGreaterThanOrEqual(name.y);
  expect(members.x + members.width).toBeLessThanOrEqual(390);
});

// As a sponsor/team lead, I can search members and paginate leaders and members independently.
test("groups-detail-member-search-and-pagination keeps member search and member paging independent from leaders", async ({ page }) => {
  await loginViaForm(page, SPONSOR.username, SPONSOR.password);

  await page.goto(`/group/${GROUPS.detailMemberPagination}/`);
  await expect(page.locator("[data-group-detail-root]")).toBeVisible();

  const membersCard = cardByHeading(page, /^Members$/);
  const teamLeadsCard = cardByHeading(page, /^Team Leads$/);

  const searchResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/groups/${GROUPS.detailMemberPagination}/members?q=${USERS.detailMemberSearch}`)
      && response.request().method() === "GET";
  });
  await page.getByRole("textbox", { name: "Search members" }).fill(USERS.detailMemberSearch);
  await membersCard.getByRole("button", { name: "Search", exact: true }).click();
  await searchResponse;

  await expect(membersCard.getByRole("link", { name: USERS.detailMemberSearch, exact: true })).toBeVisible();
  await expect(membersCard.getByRole("link", { name: USERS.detailMemberPageTwo, exact: true })).toHaveCount(0);
  await expect(teamLeadsCard.getByRole("link", { name: SPONSOR.username, exact: true })).toBeVisible();

  const clearResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/groups/${GROUPS.detailMemberPagination}/members`)
      && !response.url().includes("q=")
      && response.request().method() === "GET";
  });
  await membersCard.getByRole("button", { name: "Clear search", exact: true }).click();
  await clearResponse;

  const memberPageTwoResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/groups/${GROUPS.detailMemberPagination}/members?page=2`)
      && response.request().method() === "GET";
  });
  await membersCard.getByLabel("Next", { exact: true }).click();
  await memberPageTwoResponse;

  await expect(membersCard.getByRole("link", { name: USERS.detailMemberPageTwo, exact: true })).toBeVisible();
  await expect(teamLeadsCard.getByRole("link", { name: SPONSOR.username, exact: true })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/group/${GROUPS.detailMemberPagination}/\\?page=2$`));
});
