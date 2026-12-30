import { type Locator, type Page } from "@playwright/test";
import { expect, test } from "../support/test";

import { loginViaForm, logoutViaForm } from "../support/auth";
import { expectAccessible } from "../support/axe";
import { cardByHeading, selectFromSelect2 } from "../support/ui";

const VIEWER = {
  username: "regular16",
  password: "password",
};

const SPONSOR = {
  username: "regular17",
  password: "password",
};

const GROUPS = {
  detailFocus: "wave5-detail-focus-group",
};

const USERS = {
  detailDirectMember: "regular18",
};

const REQUIRED_AGREEMENT = "wave5-group-access-agreement";

function groupDetailUrl(groupName: string): string {
  return `/group/${groupName}/`;
}

function groupActionUrl(groupName: string): string {
  return `/api/v1/groups/${groupName}/action`;
}

function userCard(page: Page, container: Locator, username: string): Locator {
  return container.locator(".card-widget").filter({
    has: page.locator(`a[href="/user/${username}/"]`),
  }).first();
}

function actionResponse(page: Page, action: string): Promise<unknown> {
  return page.waitForResponse((response) => {
    const postData = response.request().postData() || "";
    return response.url().includes(groupActionUrl(GROUPS.detailFocus))
      && response.request().method() === "POST"
      && postData.includes(`"action":"${action}"`);
  });
}

async function confirmPendingAction(page: Page, action: string): Promise<void> {
  const response = actionResponse(page, action);
  await page.locator(".modal.d-block").getByRole("button", { name: "Confirm", exact: true }).click();
  await response;
}

async function expectDone(page: Page, message: string): Promise<void> {
  await expect(page.locator("#main").getByText(message, { exact: true })).toBeVisible();
}

async function signRequiredAgreement(page: Page): Promise<void> {
  await loginViaForm(page, USERS.detailDirectMember, SPONSOR.password);
  await page.goto(`/settings/?tab=agreements&agreement=${encodeURIComponent(REQUIRED_AGREEMENT)}`);
  const signButton = page.getByRole("button", { name: /^sign$/i });
  const signedBadge = page.getByText("Signed", { exact: true }).first();
  // Settings loads its data after mount: wait for either state before deciding whether to sign.
  await expect(signButton.or(signedBadge).first()).toBeVisible();
  if (await signButton.isVisible()) {
    await signButton.click();
    await expect(signedBadge).toBeVisible();
  }
  await logoutViaForm(page);
}

// As a user on a phone, I can read the required agreement's name inside the group's information card.
test("groups-detail-agreement-badge-stays-inside-its-card-on-a-phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, VIEWER.username, VIEWER.password);
  await page.goto(`/group/${GROUPS.detailFocus}/`);

  const card = cardByHeading(page, "Group info");
  const badge = card.locator(".badge", { hasText: REQUIRED_AGREEMENT });
  await expect(badge).toBeVisible();
  const [cardBox, badgeBox] = [await card.boundingBox(), await badge.boundingBox()];
  expect(badgeBox!.x + badgeBox!.width).toBeLessThanOrEqual(cardBox!.x + cardBox!.width);
});

// As a Team Lead on a phone, I can read a long username or group name in full and open it.
test("groups-detail-member-buttons-leave-a-long-username-whole-on-a-phone", async ({ page }) => {
  const username = "maximiliana-alexandra-hohenste";
  const memberGroup = "wave5-detail-grandchild-group";
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, SPONSOR.username, SPONSOR.password);
  await page.route(`**/api/v1/groups/${GROUPS.detailFocus}/members*`, (route) => route.fulfill({ json: {
    members: {
      q: "",
      items: [{ username, full_name: "Maximiliana-Alexandra von Hohenstein", avatar_url: "", is_leader: false }],
      pagination: { count: 1, page: 1, num_pages: 1, page_size: 30 },
    },
    member_groups: { items: [{ cn: memberGroup }] },
  } }));
  await page.goto(groupDetailUrl(GROUPS.detailFocus));

  const members = cardByHeading(page, /^Members$/);
  const card = userCard(page, members, username);
  const name = card.getByRole("link", { name: username, exact: true });
  await expect(name).toBeVisible();
  const groupName = members.getByRole("heading", { name: memberGroup, exact: true });
  for (const text of [name, groupName]) {
    await text.scrollIntoViewIfNeeded();
    // Every line of the name can be hit: nothing lies over it.
    const covered = await text.evaluate((element) => {
      const range = document.createRange();
      range.selectNodeContents(element);
      return [...range.getClientRects()].flatMap((line) =>
        [line.left + 1, line.left + line.width / 2, line.right - 1].filter(
          (x) => document.elementFromPoint(x, line.top + line.height / 2) !== element,
        ));
    });
    expect(covered).toEqual([]);
  }
  await expect(card.getByRole("button")).toHaveCount(2);
  const [cardBox, nameBox] = [(await card.boundingBox())!, (await name.boundingBox())!];
  expect(nameBox.x + nameBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width);
  // The made-up member has no profile for the link guard to open.
  await page.close();
});

// As a sponsor/team lead, I can inspect management controls, searchable select2 pickers, and agreement prerequisites before taking action.
test("groups-detail-team-membership-controls expose select2 member and group pickers with agreement prerequisites", async ({ page }) => {
  await loginViaForm(page, SPONSOR.username, SPONSOR.password);

  await page.goto(`/group/${GROUPS.detailFocus}/`);
  await expect(page.locator("[data-group-detail-root]")).toBeVisible();

  const memberSelect = page.locator('select[name="username"]');
  const groupSelect = page.locator('select[name="group_name"]');

  await expect(memberSelect).toHaveCount(1);
  await expect(groupSelect).toHaveCount(1);
  await expect(memberSelect).toHaveAttribute("data-ajax-url", /\/api\/v1\/groups\/member-users\/search$/);
  await expect(groupSelect).toHaveAttribute("data-ajax-url", /\/api\/v1\/groups\/member-groups\/search$/);

  const memberContainer = memberSelect.locator("xpath=following-sibling::span[contains(@class, 'select2')]");
  const groupContainer = groupSelect.locator("xpath=following-sibling::span[contains(@class, 'select2')]");
  await expect(memberContainer).toBeVisible();
  await expect(groupContainer).toBeVisible();
  await expect(memberContainer).toContainText("Add member by username");
  await expect(groupContainer).toContainText("Add member group by name");
  await expect(page.getByRole("button", { name: "Add", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Add group", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Stop being a Team Lead", exact: true })).toBeVisible();

  await selectFromSelect2(page, "username", VIEWER.username);
  await expect(page.getByText("wave5-group-access-agreement (Signed)", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings → Agreements", exact: true })).toBeVisible();
  await expect(page.getByText("Users must have signed required agreements before being added.", { exact: true })).toBeVisible();
  // With a pick in one picker and nothing in the other: both kinds of text box need their names.
  await expectAccessible(page);
});

// As a sponsor/team lead, I can manage membership of my group.
test("groups-detail-team-lead-manages-member-actions", async ({ page }) => {
  await signRequiredAgreement(page);
  await loginViaForm(page, SPONSOR.username, SPONSOR.password);

  await page.goto(groupDetailUrl(GROUPS.detailFocus));
  await expect(page.locator("[data-group-detail-root]")).toBeVisible();

  let teamLeadsCard = cardByHeading(page, /^Team Leads?$/);
  let membersCard = cardByHeading(page, /^Members$/);
  let directMemberCard = userCard(page, membersCard, USERS.detailDirectMember);

  await expect(directMemberCard).toBeVisible();
  await expect(directMemberCard.getByRole("button", { name: "Promote to Team Lead", exact: true })).toBeVisible();
  await expect(userCard(page, teamLeadsCard, USERS.detailDirectMember)).toHaveCount(0);

  await directMemberCard.getByRole("button", { name: "Promote to Team Lead", exact: true }).click();
  await expect(page.getByText(`Promote ${USERS.detailDirectMember} to Team Lead for this group?`, { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(directMemberCard.getByRole("button", { name: "Promote to Team Lead", exact: true })).toBeVisible();
  await expect(userCard(page, teamLeadsCard, USERS.detailDirectMember)).toHaveCount(0);

  await directMemberCard.getByRole("button", { name: "Promote to Team Lead", exact: true }).click();
  await confirmPendingAction(page, "promote_member");

  await expectDone(page, `${USERS.detailDirectMember} is now a Team Lead.`);
  await expect(userCard(page, membersCard, USERS.detailDirectMember)).toBeVisible();
  const leadersPageTwoResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/groups/${GROUPS.detailFocus}/leaders?page=2`)
      && response.request().method() === "GET";
  });
  await teamLeadsCard.getByLabel("Next", { exact: true }).click();
  await leadersPageTwoResponse;
  teamLeadsCard = cardByHeading(page, /^Team Leads?$/);
  directMemberCard = userCard(page, teamLeadsCard, USERS.detailDirectMember);
  await expect(directMemberCard).toBeVisible();
  await expect(userCard(page, membersCard, USERS.detailDirectMember)).toBeVisible();

  await directMemberCard.getByRole("button", { name: "Remove Team Lead", exact: true }).click();
  await expect(page.getByText(`Remove Team Lead access for ${USERS.detailDirectMember}?`, { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(userCard(page, teamLeadsCard, USERS.detailDirectMember)).toBeVisible();
  await expect(userCard(page, membersCard, USERS.detailDirectMember)).toBeVisible();

  await directMemberCard.getByRole("button", { name: "Remove Team Lead", exact: true }).click();
  await confirmPendingAction(page, "demote_sponsor");
  await expectDone(page, `${USERS.detailDirectMember} is no longer a Team Lead.`);
  teamLeadsCard = cardByHeading(page, /^Team Leads?$/);
  membersCard = cardByHeading(page, /^Members$/);
  await expect(userCard(page, teamLeadsCard, USERS.detailDirectMember)).toHaveCount(0);
  directMemberCard = userCard(page, membersCard, USERS.detailDirectMember);
  await expect(directMemberCard).toBeVisible();
  await expect(directMemberCard.getByRole("button", { name: "Promote to Team Lead", exact: true })).toBeVisible();

  await directMemberCard.getByRole("button", { name: "Remove member", exact: true }).click();
  await expect(page.getByText(`Remove ${USERS.detailDirectMember} from this group?`, { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(userCard(page, membersCard, USERS.detailDirectMember)).toBeVisible();

  await directMemberCard.getByRole("button", { name: "Remove member", exact: true }).click();
  await confirmPendingAction(page, "remove_member");
  // The button was far down the page: the line that says what happened comes into view.
  const removed = page.locator("#main [role=status] > .alert").filter({ hasText: `${USERS.detailDirectMember} was removed from the group.` });
  await expect(removed).toBeInViewport();
  await expect(removed).toBeFocused();
  teamLeadsCard = cardByHeading(page, /^Team Leads?$/);
  membersCard = cardByHeading(page, /^Members$/);
  await expect(userCard(page, membersCard, USERS.detailDirectMember)).toHaveCount(0);
  await expect(userCard(page, teamLeadsCard, USERS.detailDirectMember)).toHaveCount(0);

  const addMemberResponse = actionResponse(page, "add_member");
  await selectFromSelect2(page, "username", USERS.detailDirectMember);
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await addMemberResponse;
  await expectDone(page, `${USERS.detailDirectMember} was added to the group.`);
  membersCard = cardByHeading(page, /^Members$/);
  directMemberCard = userCard(page, membersCard, USERS.detailDirectMember);
  await expect(directMemberCard).toBeVisible();
  await expect(directMemberCard.getByRole("button", { name: "Promote to Team Lead", exact: true })).toBeVisible();

  const leadersPageOneResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/groups/${GROUPS.detailFocus}/leaders`)
      && !response.url().includes("page=2")
      && response.request().method() === "GET";
  });
  await teamLeadsCard.getByLabel("Previous", { exact: true }).click();
  await leadersPageOneResponse;
  teamLeadsCard = cardByHeading(page, /^Team Leads?$/);
  await expect(userCard(page, teamLeadsCard, SPONSOR.username)).toBeVisible();

  await page.getByRole("button", { name: "Stop being a Team Lead", exact: true }).click();
  await expect(page.getByText("Are you sure you want to stop being a Team Lead for this group?", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(page.getByRole("button", { name: "Stop being a Team Lead", exact: true })).toBeVisible();
  await expect(userCard(page, teamLeadsCard, SPONSOR.username)).toBeVisible();

  await page.getByRole("button", { name: "Stop being a Team Lead", exact: true }).click();
  await confirmPendingAction(page, "stop_sponsoring");
  await expectDone(page, "You are no longer a Team Lead of this group.");
  teamLeadsCard = cardByHeading(page, /^Team Leads?$/);
  await expect(page.getByRole("button", { name: "Stop being a Team Lead", exact: true })).toHaveCount(0);
  await expect(userCard(page, teamLeadsCard, SPONSOR.username)).toHaveCount(0);
  await expect(page.locator('select[name="username"]')).toHaveCount(0);
});