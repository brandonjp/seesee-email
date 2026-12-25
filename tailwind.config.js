// Builds seesee/static/tailwind.css. Run scripts/build-css.sh after adding a class
// to a template; tests/test_static_assets.py fails if one is missing from the file.
module.exports = {
  content: ["./seesee/templates/**/*.html", "./seesee/static/app.js"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        accent: "rgb(var(--color-accent) / <alpha-value>)",
        paper: "rgb(var(--color-paper) / <alpha-value>)",
        "accent-contrast": "rgb(var(--color-accent-contrast) / <alpha-value>)",
        // Dark-mode page, card, and border shades. Dark themes override these in style.css.
        gray: {
          700: "rgb(var(--color-gray-700) / <alpha-value>)",
          800: "rgb(var(--color-gray-800) / <alpha-value>)",
          900: "rgb(var(--color-gray-900) / <alpha-value>)",
        },
      },
      // Accent used as text: bright accents get a darker shade on light backgrounds.
      textColor: {
        accent: "rgb(var(--color-accent-text, var(--color-accent)) / <alpha-value>)",
        // Tailwind's own gray-500 misses 4.5:1 on the paper background.
        gray: { 500: "rgb(95 103 117 / <alpha-value>)" },
      },
    },
  },
};
