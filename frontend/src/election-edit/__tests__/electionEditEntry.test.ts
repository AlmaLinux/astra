import { afterEach, describe, expect, it, vi } from "vitest";

import { mountElectionEditPage } from "../../entrypoints/electionEdit";

describe("mountElectionEditPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
  });

  it("mounts the editor when the shell provides its API endpoints", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    const root = document.createElement("div");
    root.setAttribute("data-election-edit-root", "");
    root.dataset.electionEditApiUrl = "/api/v1/elections/0/edit";
    root.dataset.electionEditSaveApiUrl = "/api/v1/elections/0/edit/save";
    document.body.appendChild(root);

    const app = mountElectionEditPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-election-edit-vue-root]")).not.toBeNull();
  });

  it("does not mount without the edit API endpoints", () => {
    const root = document.createElement("div");
    root.setAttribute("data-election-edit-root", "");
    document.body.appendChild(root);

    expect(mountElectionEditPage(root)).toBeNull();
  });
});
