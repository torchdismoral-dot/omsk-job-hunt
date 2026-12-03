'use strict';

const API_BASE = 'https://omwork-moralcode.msk1.amvera.tech';
const REQUEST_TIMEOUT_MS = 15000;
const STATES = ['loading', 'welcome', 'error', 'empty', 'feed'];

const $ = (id) => document.getElementById(id);

let initData = '';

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

function formatDate(iso) {
  const date = iso ? new Date(iso) : null;
  if (!date || Number.isNaN(date.getTime())) return '';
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
  $('count').textContent = `${items.length} ${plural(items.length, 'вакансия', 'вакансии', 'вакансий')}`;
  showState('feed');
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
    const feed = await call('/api/vacancies');
    if (!feed.items.length) {
      showState('empty');
      return;
    }
    renderFeed(feed.items);
  } catch (error) {
    showError(errorText(error));
  }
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
  $('close-empty').addEventListener('click', closeApp);
  start();
});
