<script setup lang="ts">
// Who the settings belong to, and the sections: a list beside the content from `lg`, a menu
// naming the current section below it.
import { computed, ref } from "vue";

import BoldList from "./BoldList.vue";
import { settingsTabLabels } from "./types";
import { useSettingsPage } from "./useSettingsPage";

const page = useSettingsPage();
const { bootstrap, tabs, activeTab, identity } = page;

const sectionLinks: Record<string, { url: string; icon: string }> = {
  profile: { url: bootstrap.routeConfig.profileUrl, icon: "fa-user" },
  emails: { url: bootstrap.routeConfig.emailsUrl, icon: "fa-envelope" },
  socials: { url: bootstrap.routeConfig.socialsUrl, icon: "fa-share-alt" },
  keys: { url: bootstrap.routeConfig.keysUrl, icon: "fa-key" },
  security: { url: bootstrap.routeConfig.securityUrl, icon: "fa-lock" },
  privacy: { url: bootstrap.routeConfig.privacyUrl, icon: "fa-eye" },
  agreements: { url: bootstrap.routeConfig.agreementsUrl, icon: "fa-file-alt" },
  membership: { url: bootstrap.routeConfig.membershipUrl, icon: "fa-credit-card" },
};

const menuOpen = ref(false);
const menuButton = ref<HTMLButtonElement | null>(null);
const unsavedSections = computed(() => tabs.value.filter((tab) => page.isUnsaved(tab)).map((tab) => settingsTabLabels[tab] || tab));

function closeMenu(): void {
  if (menuOpen.value) {
    menuOpen.value = false;
    // The button hides with the menu's links, and focus must not be lost with them.
    menuButton.value?.focus();
  }
}

function choose(tab: string, event: MouseEvent): void {
  // A modified click opens the link in a new tab or window, as for any link.
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
    return;
  }
  event.preventDefault();
  page.activateTab(tab);
  closeMenu();
}
</script>

<template>
  <div @keydown.esc="closeMenu">
    <button
      ref="menuButton"
      type="button"
      class="form-select text-start fw-bold mb-3 d-lg-none"
      data-settings-menu
      aria-controls="settings-sections"
      :aria-expanded="menuOpen"
      @click="menuOpen = !menuOpen"
    >
      {{ settingsTabLabels[activeTab] || activeTab }}<template v-if="unsavedSections.length"><span class="d-inline-block rounded-circle bg-warning p-1 ms-2" aria-hidden="true"></span><span class="visually-hidden"> (unsaved changes in <BoldList :items="unsavedSections" />)</span></template>
    </button>

    <div class="card" :class="{ 'd-none d-lg-flex': !menuOpen }">
      <div class="card-body text-center d-none d-lg-block" data-settings-identity>
        <img :src="identity.avatarUrl" class="rounded-circle mb-2" style="width:96px;height:96px;object-fit:cover;" alt="Avatar">
        <h2 class="profile-username mb-1">{{ identity.fullName }}</h2>
        <div class="text-muted mb-3">{{ identity.username }}</div>
        <button type="button" class="btn btn-sm btn-outline-secondary" title="Update your avatar" @click="page.openAvatarDialog">Change avatar</button>
      </div>
      <nav id="settings-sections" class="list-group list-group-flush" aria-label="Settings sections">
        <a
          v-for="tab in tabs"
          :key="tab"
          class="list-group-item list-group-item-action d-flex align-items-center"
          :class="{ active: activeTab === tab }"
          :href="sectionLinks[tab]?.url"
          :aria-current="activeTab === tab ? 'page' : undefined"
          :data-settings-tab="tab"
          @click="choose(tab, $event)"
        ><i class="fas fa-fw me-3" :class="sectionLinks[tab]?.icon" aria-hidden="true"></i>{{ settingsTabLabels[tab] || tab }}<span v-if="page.isUnsaved(tab)" class="ms-auto" data-settings-unsaved title="Unsaved changes"><span class="d-inline-block rounded-circle bg-warning p-1" aria-hidden="true"></span><span class="visually-hidden"> (unsaved changes)</span></span></a>
      </nav>
    </div>
  </div>
</template>
