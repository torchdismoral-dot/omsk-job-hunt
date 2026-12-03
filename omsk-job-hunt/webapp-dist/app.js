'use strict';

const API_BASE = 'https://omwork-moralcode.msk1.amvera.tech';
const REQUEST_TIMEOUT_MS = 15000;
const STATES = ['loading', 'welcome', 'error', 'feed'];
const salaryLabel = (value) => `от ${value / 1000} тыс`;

const $ = (id) => document.getElementById(id);

let initData = '';
let options = null;
let requestSeq = 0;
const filters = { spheres: new Set(), remote: null, minSalary: null };

class ApiError extends Error {
  constructor(status) {
    super('HTTP ' + status);
    this.status = status;
  }
}

function webApp() {
  return window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
}

function haptic() {
  const app = webApp();
  if (app && app.HapticFeedback) app.HapticFeedback.impactOccurred('light');
}

function closeApp() {
  const app = webApp();
  if (app) app.close();
  else window.close();
}

function showState(name) {
  STATES.forEach((state) => {
    $('state-' + state).hidden = state !== name;
  });
}

function showError(message) {
  $('error-text').textContent = message;
  showState('error');
}

function errorText(error) {
  if (error instanceof ApiError && error.status === 401) {
    return 'Сессия устарела. Закрой шторку и открой её заново из чата.';
  }
  if (error instanceof ApiError) {
    return 'Сервер ответил с ошибкой. Попробуй чуть позже.';
  }
  return 'Нет связи с сервером. Проверь интернет и попробуй ещё раз.';
}

async function call(path, body) {
  const options = {
    method: body ? 'POST' : 'GET',
    headers: { Authorization: 'tma ' + initData },
    cache: 'no-store',
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS)
  };
  if (body) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(API_BASE + path, options);
  if (!response.ok) throw new ApiError(response.status);
  return response.json();
}

function plural(n, one, few, many) {
  const tail = n % 10;
  const head = n % 100;
  if (tail === 1 && head !== 11) return one;
  if (tail >= 2 && tail <= 4 && (head < 12 || head > 14)) return few;
  return many;
}

function formatSalary(salary) {
  const known = (value) => typeof value === 'number' && value > 0;
  const fmt = (value) => value.toLocaleString('ru-RU');
  const currency = !salary.currency || salary.currency === 'RUB' ? '₽' : salary.currency;
  if (known(salary.from) && known(salary.to)) return `от ${fmt(salary.from)} до ${fmt(salary.to)} ${currency}`;
  if (known(salary.from)) return `от ${fmt(salary.from)} ${currency}`;
  if (known(salary.to)) return `до ${fmt(salary.to)} ${currency}`;
  return null;
}

function localIsoDay(date) {
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function formatDate(iso) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || '');
  if (!match) return '';
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  if (Number.isNaN(date.getTime())) return '';
  if (match[0] === localIsoDay(new Date())) return 'Сегодня';
  return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}

function plainText(raw) {
  if (!raw) return '';
  const doc = new DOMParser().parseFromString(raw, 'text/html');
  return doc.body.textContent.replace(/\n{3,}/g, '\n\n').trim();
}

function isHttps(url) {
  try {
    return new URL(url).protocol === 'https:';
  } catch (error) {
    return false;
  }
}

function buildCard(template, item) {
  const card = template.content.firstElementChild.cloneNode(true);
  const field = (name) => card.querySelector(`[data-field="${name}"]`);

  field('company').textContent = item.company || 'Работодатель не указан';
  field('title').textContent = item.title;
  field('remote').hidden = !item.is_remote;

  const salary = field('salary');
  const salaryText = formatSalary(item.salary || {});
  salary.textContent = salaryText || 'Зарплата не указана';
  if (!salaryText) {
    salary.classList.remove('text-emerald-600', 'dark:text-emerald-400');
    salary.classList.add('text-slate-400', 'dark:text-zinc-500');
  }

  field('meta').textContent = [item.city, formatDate(item.published_at)].filter(Boolean).join(' · ');
  field('description').textContent = plainText(item.description) || 'Описание не указано в объявлении.';

  const link = field('link');
  if (isHttps(item.url)) {
    link.href = item.url;
    link.addEventListener('click', (event) => {
      const app = webApp();
      if (app && typeof app.openLink === 'function') {
        event.preventDefault();
        app.openLink(item.url);
      }
    });
  } else {
    link.hidden = true;
  }

  const toggle = card.querySelector('[data-toggle]');
  const body = card.querySelector('[data-collapse]');
  const chevron = card.querySelector('[data-chevron]');
  toggle.addEventListener('click', () => {
    const open = !body.classList.contains('is-open');
    body.classList.toggle('is-open', open);
    body.inert = !open;
    toggle.setAttribute('aria-expanded', String(open));
    chevron.classList.toggle('rotate-180', open);
    if (open) haptic();
  });

  return card;
}

function renderFeed(items) {
  const template = $('card-template');
  $('feed-list').replaceChildren(...items.map((item) => buildCard(template, item)));
  $('feed-empty').hidden = items.length > 0;
  $('count').textContent = items.length
    ? `${items.length} ${plural(items.length, 'вакансия', 'вакансии', 'вакансий')}`
    : '';
  showState('feed');
}

function hasActiveFilters() {
  return filters.spheres.size > 0 || filters.remote !== null || filters.minSalary !== null;
}

function feedPath() {
  const params = new URLSearchParams();
  if (filters.spheres.size) params.set('sphere', [...filters.spheres].join(','));
  if (filters.remote !== null) params.set('remote', String(filters.remote));
  if (filters.minSalary !== null) params.set('min_salary', String(filters.minSalary));
  const query = params.toString();
  return '/api/vacancies' + (query ? '?' + query : '');
}

function makeChip(key, label, onClick, extraClass) {
  const chip = document.createElement('button');
  chip.type = 'button';
  chip.dataset.chip = key;
  chip.className = 'chip' + (extraClass ? ' ' + extraClass : '');
  chip.textContent = label;
  chip.addEventListener('click', () => {
    haptic();
    onClick();
    syncFilterBar();
    loadFeed();
  });
  return chip;
}

function divider() {
  const line = document.createElement('span');
  line.className = 'chip-divider';
  line.setAttribute('aria-hidden', 'true');
  return line;
}

function toggleRemote(value) {
  filters.remote = filters.remote === value ? null : value;
}

function buildFilterBar() {
  const items = [
    makeChip('remote:true', 'Удалёнка', () => toggleRemote(true)),
    makeChip('remote:false', 'Офис', () => toggleRemote(false)),
    divider()
  ];
  (options.salary_choices || []).forEach((value) => {
    items.push(makeChip('salary:' + value, salaryLabel(value), () => {
      filters.minSalary = filters.minSalary === value ? null : value;
    }));
  });
  items.push(divider());
  (options.spheres || []).forEach((sphere) => {
    items.push(makeChip('sphere:' + sphere.key, sphere.label, () => {
      if (!filters.spheres.delete(sphere.key)) filters.spheres.add(sphere.key);
    }));
  });
  items.push(makeChip('reset', 'Сбросить', resetFilters, 'chip-reset'));

  $('filters').replaceChildren(...items);
  $('filters').hidden = false;
  syncFilterBar();
}

function syncFilterBar() {
  const active = new Set();
  if (filters.remote !== null) active.add('remote:' + filters.remote);
  if (filters.minSalary !== null) active.add('salary:' + filters.minSalary);
  filters.spheres.forEach((key) => active.add('sphere:' + key));
  $('filters').querySelectorAll('[data-chip]').forEach((chip) => {
    if (chip.dataset.chip === 'reset') {
      chip.hidden = !hasActiveFilters();
      return;
    }
    const on = active.has(chip.dataset.chip);
    chip.classList.toggle('is-active', on);
    chip.setAttribute('aria-pressed', String(on));
  });
}

function resetFilters() {
  filters.spheres.clear();
  filters.remote = null;
  filters.minSalary = null;
  syncFilterBar();
  loadFeed();
}

async function loadFeed() {
  const seq = ++requestSeq;
  $('feed-list').setAttribute('aria-busy', 'true');
  try {
    const feed = await call(feedPath());
    if (seq !== requestSeq) return;
    if (!options) {
      options = feed.options || {};
      buildFilterBar();
    }
    renderFeed(feed.items);
  } catch (error) {
    if (seq !== requestSeq) return;
    showError(errorText(error));
  } finally {
    if (seq === requestSeq) $('feed-list').removeAttribute('aria-busy');
  }
}

async function start() {
  showState('loading');
  const app = webApp();
  initData = app && app.initData ? app.initData : '';
  if (!initData) {
    showError('Открой шторку из чата с ботом: без Telegram данные не загрузить.');
    return;
  }
  try {
    const auth = await call('/api/auth', { initData });
    if (!auth.profile || !auth.profile.registered) {
      showState('welcome');
      return;
    }
  } catch (error) {
    showError(errorText(error));
    return;
  }
  await loadFeed();
}

document.addEventListener('DOMContentLoaded', () => {
  const app = webApp();
  if (app) {
    app.ready();
    app.expand();
    if (typeof app.onEvent === 'function') app.onEvent('themeChanged', applyScheme);
  }
  $('refresh').addEventListener('click', start);
  $('retry').addEventListener('click', start);
  $('close-welcome').addEventListener('click', closeApp);
  $('reset-filters').addEventListener('click', resetFilters);
  start();
});
