/* Шторка настроек OmWork.
   Форма шлёт настройки боту через Telegram.WebApp.sendData
   (нативная MainButton «Сохранить»); бот валидирует и пишет их в базу. */
'use strict';

const BG = '#0a0a0d';
const ACCENT = '#ff4a2b';
const ICONS = { omsk: '🏙️', remote: '🏠', all: '🌍' };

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

function applyChrome(app) {
  if (!app) return;
  if (typeof app.setHeaderColor === 'function') app.setHeaderColor(BG);
  if (typeof app.setBackgroundColor === 'function') app.setBackgroundColor(BG);
}

function money(value) {
  return Number(value).toLocaleString('ru-RU') + ' ₽';
}

function showNotice(text) {
  const box = document.getElementById('notice');
  box.textContent = text;
  box.hidden = false;
}

function toggleIn(set, key) {
  set.has(key) ? set.delete(key) : set.add(key);
}

function element(tag, className, text) {
  const el = document.createElement(tag);
  el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

/* Подписи приходят с сервера, поэтому узлы строим вручную, а не innerHTML. */
function button(base, checked, onClick) {
  const el = element('button', [base, checked ? base + '--checked' : ''].filter(Boolean).join(' '));
  el.type = 'button';
  el.setAttribute('aria-pressed', String(checked));
  el.addEventListener('click', onClick);
  return el;
}

function option(item, checked, onPick) {
  const el = button('option', checked, () => onPick(item.key));
  el.append(
    element('span', 'option__icon', ICONS[item.key] || '•'),
    element('span', 'option__label', item.label),
    element('span', 'option__mark')
  );
  return el;
}

function tile(item, checked, onToggle) {
  const el = button('tile', checked, onToggle);
  el.textContent = item.label;
  return el;
}

function chip(text, checked, onToggle, kind) {
  const base = kind || 'chip';
  const el = button(base, checked, onToggle);
  el.textContent = text;
  return el;
}

function renderLocations() {
  const box = document.getElementById('locations');
  box.replaceChildren(
    ...meta.locations.map((item) =>
      option(item, state.location === item.key, (key) => {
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
      tile(item, state.spheres.has(item.key), () => {
        toggleIn(state.spheres, item.key);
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
        toggleIn(state.stopGroups, item.key);
        render();
      })
    )
  );
}

function updateGauge() {
  const { min, max } = meta.salary;
  const percent = ((state.minSalary - min) / (max - min)) * 100;
  document.getElementById('gauge').style.setProperty('--p', percent.toFixed(1));
  document.getElementById('salaryValue').textContent = money(state.minSalary);
}

function renderSalary() {
  const slider = document.getElementById('salary');
  slider.min = String(meta.salary.min);
  slider.max = String(meta.salary.max);
  slider.step = String(meta.salary.step);
  slider.value = String(state.minSalary);
  updateGauge();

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

function renderStats() {
  const location = meta.locations.find((item) => item.key === state.location);
  document.getElementById('statLocation').textContent = location ? location.label : '—';
  document.getElementById('statSpheres').textContent = state.spheres.size
    ? String(state.spheres.size)
    : 'Все';
  document.getElementById('statSalary').textContent = money(state.minSalary);
  document.getElementById('statExclude').textContent = String(state.stopGroups.size);
}

function render() {
  if (!meta) return;
  renderLocations();
  renderSpheres();
  renderSalary();
  renderStopGroups();
  renderStats();
}

function greeting(app) {
  const user = app && app.initDataUnsafe && app.initDataUnsafe.user;
  const name = user && user.first_name;
  const avatar = document.getElementById('avatar');
  avatar.textContent = name ? name.charAt(0).toUpperCase() : 'O';
  return name ? 'Привет, ' + name + '!' : 'Настройки выдачи';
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
   прокручена. Вне Telegram кнопки нет. */
function setupSaveButton(app) {
  if (!app || !app.MainButton) return;
  if (typeof app.MainButton.setParams === 'function') {
    app.MainButton.setParams({ color: ACCENT, text_color: '#ffffff' });
  }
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
  applyChrome(app);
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
    updateGauge();
    renderStats();
    renderPresetHighlight();
  });
  render();
  setupSaveButton(app);
}

function renderPresetHighlight() {
  document.querySelectorAll('.preset').forEach((el, index) => {
    const active = meta.salary.choices[index] === state.minSalary;
    el.classList.toggle('preset--checked', active);
    el.setAttribute('aria-pressed', String(active));
  });
}

document.addEventListener('DOMContentLoaded', boot);
