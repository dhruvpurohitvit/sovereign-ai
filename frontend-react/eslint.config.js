import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";

export default [
  { ignores: ["dist"] },
  js.configs.recommended,
  {
    files: ["**/*.{js,jsx}"],
    languageOptions: {
      ecmaVersion: 2022,
      globals: {
        AudioContext: "readonly",
        clearInterval: "readonly",
        setInterval: "readonly",
        Blob: "readonly",
        navigator: "readonly",
        SpeechSynthesisUtterance: "readonly",
        AbortController: "readonly",
        document: "readonly",
        Event: "readonly",
        FormData: "readonly",
        console: "readonly",
        fetch: "readonly",
        localStorage: "readonly",
        window: "readonly",
      },
      parserOptions: { ecmaFeatures: { jsx: true } },
    },
    plugins: { "react-hooks": reactHooks, "react-refresh": reactRefresh },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": "warn",
      "no-unused-vars": ["error", { "argsIgnorePattern": "^_" }],
    },
  },
];
