import js from "@eslint/js";
import pluginVue from "eslint-plugin-vue";
import tseslint from "typescript-eslint";

// The recommended sets report as warnings for now, so the gate only blocks on what is known to be
// dangerous. Promote rules to "error" as the warnings are cleaned up.
function asWarnings(configs) {
  return configs.map((config) => ({
    ...config,
    rules: Object.fromEntries(
      Object.entries(config.rules ?? {}).map(([name, setting]) => [
        name,
        // Keeps rules that are off, and the options of the ones that are on.
        (Array.isArray(setting) ? setting[0] : setting) === "off" || setting === 0
          ? setting
          : Array.isArray(setting) ? ["warn", ...setting.slice(1)] : "warn",
      ]),
    ),
  }));
}

export default tseslint.config(
  { ignores: ["dist/**", "node_modules/**", "playwright-report/**", "test-results/**"] },
  // Vue's "essential" set, not "recommended": the latter is mostly formatting (attribute layout,
  // line breaks) that would mean reformatting every template.
  ...asWarnings([js.configs.recommended, ...tseslint.configs.recommended, ...pluginVue.configs["flat/essential"]]),
  {
    files: ["**/*.vue"],
    languageOptions: { parserOptions: { parser: tseslint.parser } },
  },
  {
    rules: {
      // vue-tsc already reports undefined names, and ESLint does not know the DOM globals of .vue files.
      "no-undef": "off",
      // A leading underscore marks a parameter that exists only to keep the signature (test doubles).
      "@typescript-eslint/no-unused-vars": ["warn", { argsIgnorePattern: "^_" }],
      // API text is rendered as text; v-html needs a disable comment that says where the HTML is sanitised.
      "vue/no-v-html": "error",
      // Implements the `<!-- eslint-disable -->` comments in templates; as a warning, `--quiet` would skip it
      // and the comments above would stop working.
      "vue/comment-directive": "error",
    },
  },
);
