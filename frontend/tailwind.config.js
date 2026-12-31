/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        paper: "var(--paper)",
        card: "var(--card)",
        ink: "var(--ink)",
        muted: "var(--muted)",
        line: "var(--line)",
        accent: "var(--accent)",
      },
      boxShadow: {
        paper: "0 1px 2px rgba(36, 33, 30, 0.04), 0 8px 24px rgba(36, 33, 30, 0.05)",
      },
    },
  },
  plugins: [],
};
