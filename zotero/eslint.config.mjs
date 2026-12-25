// @ts-check Let TS check this config file

import zotero from "@zotero-plugin/eslint-config";
import globals from "globals";

export default [
  { ignores: ["src/generated/**"] },
  ...zotero({
    overrides: [
      {
        files: ["**/*.ts"],
        rules: {
          "@typescript-eslint/no-unused-vars": [
            "error",
            { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
          ],
        },
      },
      {
        // dev/ and test/run-unit.mjs hold node-side tooling, not plugin code.
        files: ["dev/**/*.{js,mjs,cjs}", "test/**/*.mjs"],
        languageOptions: {
          globals: { ...globals.node },
        },
      },
    ],
  }),
];
