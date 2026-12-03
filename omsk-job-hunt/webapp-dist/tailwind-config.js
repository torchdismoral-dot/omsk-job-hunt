tailwind.config = {
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        accent: { DEFAULT: '#ff4a2b', soft: '#ff9a1f' },
        ink: '#0a0a0d'
      },
      fontFamily: {
        sans: ['-apple-system', 'BlinkMacSystemFont', '"Segoe UI"', 'Roboto', 'Arial', 'sans-serif']
      }
    }
  }
};

function applyScheme() {
  const app = window.Telegram && window.Telegram.WebApp;
  const dark = app && app.colorScheme
    ? app.colorScheme === 'dark'
    : window.matchMedia('(prefers-color-scheme: dark)').matches;
  document.documentElement.classList.toggle('dark', dark);
}

applyScheme();
