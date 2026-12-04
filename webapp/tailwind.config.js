/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        tgBg: "var(--tg-theme-bg-color, #0f172a)",
        tgSecondary: "var(--tg-theme-secondary-bg-color, #1e293b)",
        tgText: "var(--tg-theme-text-color, #f8fafc)",
        tgHint: "var(--tg-theme-hint-color, #94a3b8)",
        tgButton: "var(--tg-theme-button-color, #2563eb)",
        tgButtonText: "var(--tg-theme-button-text-color, #ffffff)",
      },
    },
  },
  plugins: [],
};
