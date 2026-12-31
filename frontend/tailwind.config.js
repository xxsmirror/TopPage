/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        canvas: "var(--bg-canvas)",
        card: "var(--bg-card)",
        inset: "var(--bg-inset)",
        line: "var(--border-line)",
        ink: "var(--text-primary)",
        muted: "var(--text-secondary)",
        accent: "var(--accent-orange)",
        alive: "var(--led-alive)",
        dead: "var(--led-dead)",
        danger: "var(--danger)",
      },
      borderRadius: {
        DEFAULT: "6px",
        md: "6px",
        lg: "6px",
        xl: "6px",
      },
      fontFamily: {
        mono: [
          '"Cascadia Mono"',
          '"JetBrains Mono"',
          "Consolas",
          "ui-monospace",
          "monospace",
        ],
      },
    },
  },
  plugins: [],
};
