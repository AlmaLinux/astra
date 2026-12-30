// Jazzmin links "See Profile" to the account's admin page, which a FreeIPA account doesn't have, and
// offers no setting for it. Astra's home page redirects to the signed-in person's own profile.
document.querySelector("#jazzy-usermenu .user-footer a")?.setAttribute("href", "/");
