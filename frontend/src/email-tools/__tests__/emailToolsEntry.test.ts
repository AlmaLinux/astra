import { afterEach, describe, expect, it, vi } from "vitest";

import { mountEmailTemplateEditorPage } from "../../entrypoints/emailTemplateEditor";
import { mountEmailTemplatesPage } from "../../entrypoints/emailTemplates";
import { mountMailImagesPage } from "../../entrypoints/mailImages";

function buildRoot(attributeName: string, attributes: Record<string, string>): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute(attributeName, "");
  for (const [key, value] of Object.entries(attributes)) {
    root.setAttribute(key, value);
  }
  document.body.appendChild(root);
  return root;
}

const templatesAttributes = {
  "data-email-templates-api-url": "/api/v1/email-tools/templates/detail",
  "data-email-template-create-url": "/email-tools/templates/new/",
  "data-email-template-edit-url-template": "/email-tools/templates/__template_id__/",
  "data-email-template-delete-url-template": "/api/v1/email-tools/templates/__template_id__/delete",
};

const editorAttributes = {
  "data-email-template-editor-api-url": "/api/v1/email-tools/templates/new/editor",
  "data-email-template-list-url": "/email-tools/templates/",
  "data-email-template-edit-url-template": "/email-tools/templates/__template_id__/",
  "data-email-template-submit-url": "/api/v1/email-tools/templates/create",
  "data-email-template-preview-url": "/api/v1/email-tools/templates/render-preview",
};

const imagesAttributes = {
  "data-mail-images-api-url": "/api/v1/email-tools/images/detail",
  "data-mail-images-upload-url": "/api/v1/email-tools/images/upload",
  "data-mail-images-delete-url": "/api/v1/email-tools/images/delete",
};

describe("emailTools entrypoints", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("mounts each shell, which loads its data from its API", () => {
    // Never resolves: these checks are about mounting, the pages' own tests cover what loads.
    const fetchMock = vi.fn(() => new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", fetchMock);

    expect(mountEmailTemplatesPage(buildRoot("data-email-templates-root", templatesAttributes))).not.toBeNull();
    expect(mountEmailTemplateEditorPage(buildRoot("data-email-template-editor-root", editorAttributes))).not.toBeNull();
    expect(mountMailImagesPage(buildRoot("data-mail-images-root", imagesAttributes))).not.toBeNull();

    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      "/api/v1/email-tools/templates/detail",
      "/api/v1/email-tools/templates/new/editor",
      "/api/v1/email-tools/images/detail",
    ]);
  });

  it("does not mount a shell without its API URL", () => {
    const { "data-email-templates-api-url": _templatesApi, ...templatesWithoutApi } = templatesAttributes;
    const { "data-email-template-editor-api-url": _editorApi, ...editorWithoutApi } = editorAttributes;
    const { "data-mail-images-api-url": _imagesApi, ...imagesWithoutApi } = imagesAttributes;

    expect(mountEmailTemplatesPage(buildRoot("data-email-templates-root", templatesWithoutApi))).toBeNull();
    expect(mountEmailTemplateEditorPage(buildRoot("data-email-template-editor-root", editorWithoutApi))).toBeNull();
    expect(mountMailImagesPage(buildRoot("data-mail-images-root", imagesWithoutApi))).toBeNull();
  });
});
