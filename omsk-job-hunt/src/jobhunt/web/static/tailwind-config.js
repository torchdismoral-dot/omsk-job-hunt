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

const THEME_KEY = 'omwork-theme';
const THEME_MODES = ['light', 'dark', 'system'];

function readThemeMode() {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    return THEME_MODES.includes(saved) ? saved : null;
  } catch (error) {
    return null;
  }
}

function telegramIsDark() {
  const app = window.Telegram && window.Telegram.WebApp;
  if (app && app.colorScheme) return app.colorScheme === 'dark';
  return window.matchMedia('(prefers-color-scheme: dark)').matches;
}

function applyScheme() {
  const saved = readThemeMode();
  const dark = saved === 'dark' || (saved !== 'light' && telegramIsDark());
  document.documentElement.classList.toggle('dark', dark);
}

applyScheme();
