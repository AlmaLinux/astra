import { describe, expect, it } from "vitest";

import { useLatestRequest } from "../composables/useLatestRequest";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("useLatestRequest", () => {
  it("applies only the newest request's result, whatever order the answers arrive in", async () => {
    const { isLoading, run } = useLatestRequest();
    const applied: string[] = [];
    const first = deferred<string>();
    const second = deferred<string>();

    const firstRun = run(() => first.promise, (value) => applied.push(value), "failed");
    const secondRun = run(() => second.promise, (value) => applied.push(value), "failed");
    second.resolve("page 3");
    await secondRun;
    expect(isLoading.value).toBe(false);
    first.resolve("page 2");
    await firstRun;

    expect(applied).toEqual(["page 3"]);
  });

  it("keeps loading until the newest request settles, and ignores an outdated failure", async () => {
    const { isLoading, error, run } = useLatestRequest();
    const first = deferred<string>();
    const second = deferred<string>();

    const firstRun = run(() => first.promise, () => undefined, "failed");
    const secondRun = run(() => second.promise, () => undefined, "failed");
    first.reject(new Error("boom"));
    expect(await firstRun).toBe(true);
    expect(isLoading.value).toBe(true);
    expect(error.value).toBe("");

    second.reject(new Error("boom"));
    expect(await secondRun).toBe(false);
    expect(isLoading.value).toBe(false);
    expect(error.value).toBe("failed");
  });
});
