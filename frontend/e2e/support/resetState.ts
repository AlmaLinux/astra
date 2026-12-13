import { readFileSync } from "node:fs";

// scripts/auth-profile-e2e.sh captures each *_reset command's JSON output to a file and exports its path in envVar.
export function readResetState<T>(envVar: string): T {
  const resetStatePath = process.env[envVar];
  if (!resetStatePath) {
    throw new Error(`${envVar} is required for these Playwright specs.`);
  }

  return JSON.parse(readFileSync(resetStatePath, "utf-8")) as T;
}
