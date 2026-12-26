import type { Config } from "tailwindcss";

// The same tokens as app/globals.css, for Tailwind classes.
const config: Config = {
  content: [
    "./app/**/*.{ts,tsx}",
    "./components/**/*.{ts,tsx}",
    "./lib/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        primary: {
          DEFAULT: "#003366",
          80: "#1A4D80",
          60: "#336699",
          30: "#99BBDD",
          10: "#E0EAF4",
        },
        gold: {
          DEFAULT: "#C8982A",
          light: "#E8C46A",
        },
        dark: "#1C1C2E",
        mid: "#5A6472",
        light: "#F4F6F9",
      },
      fontFamily: {
        display: ["Fraunces", "Georgia", "serif"],
        body: ["Plus Jakarta Sans", "sans-serif"],
      },
      borderRadius: {
        card: "12px",
      },
    },
  },
  plugins: [],
};

export default config;
