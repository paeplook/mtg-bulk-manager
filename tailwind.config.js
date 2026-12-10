// Genera static/tailwind.css a partir de las plantillas:
//   npx tailwindcss@3 -c tailwind.config.js -o static/tailwind.css --minify
module.exports = {
  content: ["./templates/**/*.html", "./static/**/*.js"],
  darkMode: "class",
  theme: { extend: {} },
};
