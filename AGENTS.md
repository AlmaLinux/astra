# AGENTS instructions

- If you're not entirely sure how to use a library or module, look it up. Find the source code,
  docs, whatever. It's ok to ask the user for a link to the documentation or code if needed.
  - Noggin source code: githubRepo `fedora-infra/noggin`
  - FreeIPA FAS extensions (user/group attributes): githubRepo `fedora-infra/freeipa-fas`
  - python-freeipa: githubRepo `waldur/python-freeipa`
  - django-post-office: githubRepo `ui/django-post_office`. Use this for all email needs (sending emails, email templates, etc.)
  - django-ses: githubRepo `django-ses/django-ses`
- Add clean code with sensible comments. Consider what you're implementing and the context, as well
  as how you can generalize functions to reduce code duplication and sources of bugs.
- If you can reuse something already implemented elsewhere, do it. Add the least amount of code possible (but make sure all error conditions are covered!)
- NEVER try to commit your changes. The user will deal with commits, you are not to touch `git commit` ever.
  - Be very careful when trying to run `git checkout` to undo some changes, there may be staged changes and you shouldn't overrite them.

## Python Coding Guidelines

- Write for Python 3.15. Do NOT write code to support earlier versions of Python. Always use modern Python practices appropriate for Python 3.15.
- Always use full type annotations, generics, and other modern practices.
- Always use full, absolute imports for paths.
- ALWAYS use `@override` decorators to override methods from base classes.
  This is a modern Python practice and helps avoid bugs.
- Avoid writing trivial wrapper functions.
- Prefer f-strings over %-formatting.

### Types and Type Annotations

- Always use full type annotations, generics, and other modern practices.
- Use modern union syntax: `str | None` instead of `Optional[str]`, `dict[str]` instead
  of `Dict[str]`, `list[str]` instead of `List[str]`, etc.
- Never use/import `Optional` for new code.
- Use modern enums like `StrEnum` if appropriate.
- One exception to common practice on enums: If an enum has many values that are
  strings, and they have a literal value as a string (like in a JSON protocol), it’s
  fine to use lower_snake_case for enum values to match the actual value.
  This is more readable than LONG_ALL_CAPS_VALUES, and you can simply set the value to
  be the same as the name for each.
  For example:
  ```python
  class MediaType(Enum):
    """
    Media types. For broad categories only, to determine what processing
    is possible.
    """

    text = "text"
    image = "image"
    audio = "audio"
    video = "video"
    webpage = "webpage"
    binary = "binary"
  ```

### Guidelines for Comments

- Comments should be EXPLANATORY: Explain *WHY* something is done a certain way and not
  just *what* is done.

- Comments should be CONCISE: Remove all extraneous words.

- DO NOT use comments to state obvious things or repeat what is evident from the code.
  Here is an example of a comment that SHOULD BE REMOVED because it simply repeats the
  code, which is distracting and adds no value:
  ```python
  if self.failed == 0:
      # All successful
      return "All tasks finished successfully"
  ```

### Guidelines for Backward Compatibility

- When changing code in a library or general function, if a change to an API or library
  will break backward compatibility, MENTION THIS to the user.

- DO NOT implement additional code for backward compatiblity (such as extra methods or
  variable aliases or comments about backward compatibility) UNLESS the user has
  confirmed that it is necessary.

## Template Coding Guidelines

- Use `{% empty %}` in templates, instead of `{% if %}{% for _ in _ %}{% endfor %}{% else %}`
- Don't use javascript confirmations; use the Vue `ConfirmModal` / `VueModal` (`frontend/src/shared/components`). `ConfirmModal` can post by itself (`actionUrl`) and keeps errors inside the open modal. The `_modal_*.html` partials are only for Django admin templates.
- If you add new email templates listed in `settings.py`, make sure they're listed in `configured_email_template_names`
- never use the character `’` (U+2019), use `'`.
- Form validation standard: forms inherit `StyledForm`/`StyledModelForm` and the server stays the authority (`form_payload` for the API, `form_errors_response` for rejections). In Vue, render every labelled control with `shared/components/FormField.vue` (label, required marker, help, errors), and gate `novalidate` forms with `shared/composables/useFormValidation.ts` (`validateForm` on submit, `onFieldBlur`/`onFieldInput` on the form; page-specific rules go in its callback via `setCustomValidity()`). See `docs/form-validation.md`.

## DRY + Single Source of Truth (required)

Before introducing new helpers/constants:
- Search the repo for existing equivalents (setting names, helper functions, payload shapes) and reuse them.
- Do not add “wrapper” functions that merely forward arguments or return `settings.*` unless they add real semantics and are used in 2+ places.
- Avoid convoluted constructions like `signed = username in { str(u).strip() for u in (getattr(agreement, "users", []) or []) if str(u).strip() }` when simply `signed = username in agreement.users` will do. You need to have a very valid reason for writing convoluted code.
- Avoid getattr (required)
  - Do not use `getattr()` for normal application code.
  - Prefer direct access (obj.attr, settings.X, module.NAME) and let errors surface during tests.
  - Only use `getattr()` when one of these is true:
    - You’re dealing with duck-typed / optional interfaces (e.g., template tags handling User | AnonymousUser | SimpleNamespace).
    - You’re interacting with threadlocals / request objects where the attribute may or may not exist; prefer `hasattr()` + direct access, or try/except AttributeError.
    - You’re probing optional third-party APIs (feature detection), where the attribute genuinely may not exist.
  - If you use `getattr()`, you must:
    - Add a short comment explaining why direct access isn’t safe here.
    - Avoid “double defaults” (don’t mirror defaults already defined in settings or upstream data prep).
- Treat any new `getattr()` in core app code as a regression unless justified by one of the allowed cases above.

When you notice duplicated logic across files:
- Refactor only if it reduces the number of implementations/branches. Moving code into a new module is not enough if the same logic still exists in multiple wrappers.
- Prefer a small shared primitive API (e.g. `make_signed_token(payload)` / `read_signed_token(token)`) over per-feature wrappers.
- Prefer removing indirection over adding it (don’t introduce `_ttl()` / `_salt()` helpers that just return settings).

Common-code-first rule (required):
- If a request changes behavior that is already computed by an existing helper/function, DO NOT re-implement that logic in views/templates/callers.
- First, adapt the shared helper so it can serve both old and new call sites (for example: return a queryset/list used by both a boolean check and additional filtering).
- Then make existing call sites consume that helper output (instead of cloning query/filter code nearby).
- Only add a new helper when it becomes the single source of truth used by 2+ call sites immediately.
- If you are about to copy even ~3 lines of business-rule query logic from another function, stop and refactor the original shared function instead.

Guardrails:
- Avoid “double defaults” (a default in settings + another default in code) because it silently diverges.
- Prefer deleting code over adding code during refactors.
- If a fix starts ballooning into lots of new production code, pause and reassess. Prefer the smallest change that satisfies the requirement, and avoid adding new layers/abstractions unless the product behavior truly needs it.

When tests/mocks constrain refactors:
- Prefer the smallest change that satisfies the failing test (or new requirement). Why: tests encode current behavior and constraints; working with them reduces risk and review overhead.
- Do not introduce new abstractions, layers, or reshaped APIs just to make a refactor feel “cleaner”. Why: this is a common source of scope creep and makes future changes harder to reason about.
- If a larger redesign is genuinely needed, stop and surface it explicitly (what breaks, what needs to change, what the migration plan is). Why: it should be a deliberate decision, not an incidental byproduct of a bugfix.
- Do not expand mocks/stubs to accommodate a new architecture unless the product behavior changed. Why: tests should validate behavior, not be rewritten to follow an unrequested design.

Pre-change checklist (must answer mentally before finishing):
- Did I add a fallback that’s already configured elsewhere?
- Did I reduce the number of implementations, or just relocate code?
- Can any new wrappers be deleted without changing call sites? If yes, delete them.

- Do Test-Driven development: Add tests before you implement a new feature, make sure they cover all the
  failure scenarios and that they really *do* fail. Then implement the new feature and make sure your tests pass.
  - Whenever I report a problem or request a new feature, I WANT YOU TO CREATE A TEST CASE FIRST, RUN THE TESTS TO SHOW THE FAILURE, AND ONLY THEN DO YOU FIX IT (and then run the tests again)
- DO NOT write trivial or obvious tests that are evident directly from code, such as
  assertions that confirm the value of a constant setting.
- DO NOT write trivial tests that test something we know already works, like
  instantiating a Pydantic object.
- DO NOT write tests that read source files to assert that a helper, function name or string exists
  or is absent; test behaviour through views/APIs instead. Name-pinning tests block refactors without
  catching bugs. (Repo-wide policy lints, such as the brand style-book checks, are the exception.)

## Python dependencies

- `requirements.txt` declares intent (the direct dependencies and their acceptable ranges).
  `requirements.lock` pins every resolved version, transitive ones included, and is what
  image builds install via `pip install -r requirements.txt -c requirements.lock`.
- Never hand-edit `requirements.lock`. Add or change a dependency in `requirements.txt`,
  then regenerate with `scripts/update-requirements-lock.sh` and commit both files.
- `scripts/update-requirements-lock.sh --check` fails when the lock is stale; run it if a
  build installs something unexpected.
- Why this exists: the lock was added after an unpinned `Django>=6.0.5,<7.0` let production
  rebuild onto Django 6.1 while dev stayed on 6.0, which broke the FreeIPA admin changelists.

## Test tips
- You don't need to restart the web container after code changes; it refreshes automatically.
- This is python, you don't need to compile the code.
- The backend suite needs only Postgres (CI runs it in the `test` job of `.github/workflows/deploy.yml`): the test runner stores uploads in memory, so tests never touch the dev MinIO bucket.
- Backend tests never reach a real FreeIPA server (the test runner raises `UnmockedFreeIPACallError` on any such call, even with the dev VM up). Patch the users, groups and agreements a test needs (`make_freeipa_user` + `patch_freeipa_users`, `patch_freeipa_groups`, `patch_election_groups`) and log in with `login_as_freeipa` as a patched user.
- You can smoke-test Django with: `podman-compose exec -T web python manage.py check`
- Playwright auth/profile E2E contract for this repo:
  - Start the normal dev stack with: `podman-compose -p astra-dev up -d`
  - Start the isolated E2E stack with: `podman-compose -p astra-e2e --env-file .env.e2e -f docker-compose.yml -f docker-compose.e2e.yml up -d db minio minio_init web mailpit`
  - Reset the E2E auth/profile scenario with: `podman-compose -p astra-e2e --env-file .env.e2e -f docker-compose.yml -f docker-compose.e2e.yml exec -T web python manage.py auth_profile_reset`
  - Install the browser dependency from `frontend/` with: `npm ci && npm run e2e:install`
  - Run the checked-in Playwright spec from `frontend/` with: `cd frontend && npm run e2e:auth`
  - Theme-specific Playwright runs from `frontend/` are available via: `npm run e2e:auth` and focused theme commands such as `npm run e2e:membership-self-service`
  - Prefer the checked-in wrapper for routine local runs: `scripts/auth-profile-e2e.sh` (default run, `down` to stop the isolated E2E stack)
  - The wrapper also supports focused runs via `scripts/auth-profile-e2e.sh run --theme <theme>` (`scripts/auth-profile-e2e.sh help` lists the themes) and `scripts/auth-profile-e2e.sh run --scenario <scenario-name>`; all wrapper themes are expected to pass
  - The dev stack stays on `http://127.0.0.1:8000` with Vite on `http://127.0.0.1:5173`; the E2E stack uses the `.env.e2e` port block and serves built assets from `http://127.0.0.1:18000`
- You can run more tests with: `podman-compose exec -T web python manage.py test --noinput`
  - IMPORTANT: There are a lot of tests and they take a while to run, plus it's hard to miss the relevant output.
    Run the full test suite like this: `podman-compose exec -T web python manage.py test --keepdb 2>&1 | grep -E "^(FAIL|ERROR|OK|FAILED|Ran | *Unmocked )"`. This will show you *which* tests fail and then you can run just those to see the details.
    A run that lists `Unmocked FreeIPA call`s has failed (exit code 1, and red CI) even when it says `OK`: patch what the named tests look up.
    `--keepdb` may sometimes give stale results, use `podman-compose exec -T web python manage.py test --noinput 2>&1 | grep -E "^(FAIL|ERROR|OK|FAILED|Ran | *Unmocked )"` to refresh the test db.
    Run a specific test like this: `podman-compose exec -T web python manage.py test --noinput -v 2 core.tests.test_elections_eligibility_org_reps`
- Add ruff after you're done making changes: `podman-compose exec -T web ruff check --fix /app/astra_app`
- Stop and restart everything: `podman-compose down && podman-compose up -d --build`. NEVER RUN `podman-compose down -v` as that will delete your database!

## APIs

This project should expose a JSON REST API (under `/api/`) to retrieve the data needed by the Vue 3 interface. The REST API should return **data only**, no URLs, no text labels, no UI concerns at all. The Vue 3 layer should take care of formatting the input data as needed, generating URLs using the data from the API, etc. The API should return the minimal data needed by the UI, but it's 100% the UI's job to format it and present it as needed.

The Djange page routes are a thin Vue shell, the REST endpoints are the data source.

- All `/api/v1` JSON keys are snake_case (`core.tests.utils_test_data.camel_case_key_paths` checks a payload).
- Errors: `json_error(msg, status)` for failures, `form_errors_response(form)` for form errors, `BlockedAction` for preconditions. `ApiJsonErrorMiddleware` turns `Http404`/`PermissionDenied` under `/api/` into JSON, so APIs may raise them. Every API view has a method decorator (`json_get_only`/`json_post_only`/`json_methods_only`); page views are `require_safe`.
- Page shells don't embed `json_script` data payloads: the Vue fetches its API on mount and shows a loading state and a load-error alert. A page showing one resource in several places mounts one Vue app and `<Teleport>`s into the server-rendered slots, so the resource is fetched once.
- URLs: build URL templates with `core.views_utils.url_template(route, **{kwarg: "name"})` (`__name__` placeholders, never numeric sentinels). Links to user profiles, organizations, membership requests, groups and elections come from `shared/urlTemplates.ts` (`userProfileUrl()` etc.), backed by base.html's `#site-url-templates`; don't add per-page templates for those.
- CSRF: `shared/http.ts` sends the CSRF cookie itself; only the anonymous auth pages pass a token in their bootstrap.
- Anonymous flows (password reset, password expired, OTP sync, registration) are `/api/v1/auth/...` endpoints (`json_methods_only("GET", "POST")` + `json_anonymous_only`; GET returns the form payload, POST submits). Their page routes are `anonymous_shell_view` shells. Success flashes a Django message and returns `{"ok": true}`; the Vue then navigates.
- Sanctioned exception to "data only": the membership note timelines send server-rendered, sanitised `rendered_html` (one server-side markdown renderer, see `core/membership_notes_timeline.py`), shown with `v-html`.
- Reuse before writing: `search_freeipa_groups` (sorts before callers limit), `user_helpers.full_names_by_username` / `user_list_items`, `shared/selectChoices.ts`, `shared/components/ListEditor.vue`, `shared/plural.ts`, `shared/dateFormatting.ts` (one calendar style: "Mar 6, 2026"), `shared/pagination.ts` + `PaginationNav`, `useRoutedList`.
- Email templates are saved only through `api-email-template-edit` / `api-email-template-create` (send-mail permission). Compose cards get save buttons only when the page passes `saveUrlTemplate` + `saveAsUrl`.
