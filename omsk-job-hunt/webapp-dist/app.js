/* Шторка настроек OmWork.
   Фаза B: форма шлёт настройки боту через Telegram.WebApp.sendData
   (нативная MainButton «Сохранить»); бот валидирует и пишет их в базу. */
'use strict';

let meta = null;

const state = {
  location: 'omsk',
  spheres: new Set(),
  stopGroups: new Set(),
  minSalary: 40000
};

function webApp() {
  const tg = window.Telegram && window.Telegram.WebApp;
  return tg && tg.initDataUnsafe ? tg : null;
}

/* Тема Telegram подставляется поверх CSS-фолбэка: в шторке и в браузере
   страница выглядит одинаково правильно. */
function applyTheme(app) {
  const params = (app && app.themeParams) || {};
  const pairs = [
    ['--tg-bg', params.bg_color],
    ['--tg-text', params.text_color],
    ['--tg-hint', params.hint_color],
    ['--tg-card', params.secondary_bg_color],
    ['--tg-accent', params.button_color]
  ];
  pairs.forEach(([name, value]) => {
    if (value) document.documentElement.style.setProperty(name, value);
  });
}

function money(value) {
  return Number(value).toLocaleString('ru-RU') + ' ₽';
}

function showNotice(text) {
  const box = document.getElementById('notice');
  box.textContent = text;
  box.hidden = false;
}

/* Подписи приходят с сервера, поэтому узлы строим вручную, а не innerHTML. */
function option(item, checked, radio, onPick) {
  const el = document.createElement('div');
  el.className = ['option', radio ? 'option--radio' : '', checked ? 'option--checked' : '']
    .filter(Boolean)
    .join(' ');
  const mark = document.createElement('span');
  mark.className = 'option__mark';
  const label = document.createElement('span');
  label.className = 'option__label';
  label.textContent = item.label;
  el.append(mark, label);
  el.addEventListener('click', () => onPick(item.key));
  return el;
}

function chip(text, checked, onToggle, kind) {
  const base = kind || 'chip';
  const el = document.createElement('button');
  el.type = 'button';
  el.className = [base, checked ? base + '--checked' : ''].filter(Boolean).join(' ');
  el.textContent = text;
  el.addEventListener('click', onToggle);
  return el;
}

function renderLocations() {
  const box = document.getElementById('locations');
  box.replaceChildren(
    ...meta.locations.map((item) =>
      option(item, state.location === item.key, true, (key) => {
        state.location = key;
        render();
      })
    )
  );
}

function renderSpheres() {
  const box = document.getElementById('spheres');
  box.replaceChildren(
    ...meta.spheres.map((item) =>
      option(item, state.spheres.has(item.key), false, (key) => {
        state.spheres.has(key) ? state.spheres.delete(key) : state.spheres.add(key);
        render();
      })
    )
  );
}

function renderStopGroups() {
  const box = document.getElementById('stopGroups');
  box.replaceChildren(
    ...meta.stop_groups.map((item) =>
      chip(item.label, state.stopGroups.has(item.key), () => {
        state.stopGroups.has(item.key) ? state.stopGroups.delete(item.key) : state.stopGroups.add(item.key);
        render();
      })
    )
  );
}

function renderSalary() {
  const slider = document.getElementById('salary');
  slider.min = String(meta.salary.min);
  slider.max = String(meta.salary.max);
  slider.step = String(meta.salary.step);
  slider.value = String(state.minSalary);
  document.getElementById('salaryValue').textContent = money(state.minSalary);

  const presets = document.getElementById('salaryPresets');
  presets.replaceChildren(
    ...meta.salary.choices.map((value) =>
      chip(money(value), value === state.minSalary, () => {
        state.minSalary = value;
        render();
      }, 'preset')
    )
  );
}

function render() {
  if (!meta) return;
  renderLocations();
  renderSpheres();
  renderSalary();
  renderStopGroups();
}

function greeting(app) {
  const user = app && app.initDataUnsafe && app.initDataUnsafe.user;
  return user && user.first_name
    ? 'Привет, ' + user.first_name + '! Отметь, что важно.'
    : 'Отметь, что важно.';
}

async function loadMeta() {
  const response = await fetch('meta.json', { cache: 'no-store' });
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json();
}

function payload() {
  return JSON.stringify({
    v: 1,
    location: state.location,
    spheres: Array.from(state.spheres),
    stop_groups: Array.from(state.stopGroups),
    min_salary: state.minSalary
  });
}

/* Сохраняет нативная MainButton Telegram: её видно даже когда страница
   прокручена, и она не спорит с разметкой. Вне Telegram кнопки нет. */
function setupSaveButton(app) {
  if (!app || !app.MainButton) return;
  app.MainButton.setText('Сохранить');
  app.MainButton.show();
  app.MainButton.onClick(() => {
    app.sendData(payload());
    app.MainButton.hide();
    showNotice('Отправлено боту: подтверждение и свежая подборка придут в чат.');
  });
}

async function boot() {
  const app = webApp();
  applyTheme(app);
  if (app) {
    app.ready();
    app.expand();
  } else {
    showNotice('Это страница бота: открой её через кнопку в чате, иначе настройки не сохранятся.');
  }
  try {
    meta = await loadMeta();
  } catch (error) {
    showNotice('Не удалось загрузить справочники: ' + error.message);
    return;
  }
  state.minSalary = meta.salary.default;
  document.getElementById('greeting').textContent = greeting(app);
  document.getElementById('salary').addEventListener('input', (event) => {
    state.minSalary = Number(event.target.value);
    document.getElementById('salaryValue').textContent = money(state.minSalary);
  });
  render();
  setupSaveButton(app);
}

document.addEventListener('DOMContentLoaded', boot);
