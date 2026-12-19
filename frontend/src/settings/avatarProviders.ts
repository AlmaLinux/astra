interface AvatarProviderInfo {
  label: string;
  /** Where the user manages their avatar; absent for sources they cannot manage elsewhere. */
  manageUrl?: string;
}

// Keyed by the `avatar_provider` code of the settings API (core.views_settings._avatar_provider_code).
const AVATAR_PROVIDERS: Record<string, AvatarProviderInfo> = {
  libravatar: { label: "Libravatar", manageUrl: "https://www.libravatar.org/" },
  gravatar: { label: "Gravatar", manageUrl: "https://gravatar.com/" },
  local: { label: "Local upload" },
  default: { label: "Default" },
};

export function avatarProviderInfo(code: string): AvatarProviderInfo {
  return AVATAR_PROVIDERS[code] ?? { label: code || "Unknown" };
}
