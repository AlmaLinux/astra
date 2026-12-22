import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { defineComponent, onBeforeUnmount } from "vue";

describe("test setup", () => {
  // Not a vi.fn(): vitest clears mock calls between tests.
  let unmounts = 0;

  it("mounts a page that cleans up when it goes away", () => {
    mount(defineComponent({
      setup() {
        onBeforeUnmount(() => {
          unmounts += 1;
        });
        return () => null;
      },
    }));
    expect(unmounts).toBe(0);
  });

  // A page left mounted keeps its timers, which can fire after jsdom is gone and fail the whole run.
  it("has unmounted the previous test's page", () => {
    expect(unmounts).toBe(1);
  });
});
