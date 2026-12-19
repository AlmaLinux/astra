/** A user as the API names one: the username plus the display name. */
export interface UserSummary {
  username: string;
  full_name: string;
}

/** A `UserSummary` that also carries the avatar, for member grids and cards. */
export interface UserSummaryWithAvatar extends UserSummary {
  avatar_url: string;
}
