'use strict';

const API_BASE = 'https://omwork-moralcode.msk1.amvera.tech';
const REQUEST_TIMEOUT_MS = 15000;
const LETTER_TIMEOUT_MS = 40000;
const MONITOR_PATH = '/api/admin/monitor';
const STATES = ['loading', 'error', 'feed', 'profile', 'analytics', 'monitor', 'freelance', 'no-bot', 'demo'];
const BOT_LINK = 'https://t.me/omwork_bot';
const PREMIUM_PRICE = 'Купить за 100 ₽';
const PAYMENT_ERROR = 'Не удалось открыть оплату. Попробуй ещё раз.';
const TOAST_MS = 2200;
const salaryLabel = (value) => `от ${value / 1000} тыс`;
const EMPTY_DESCRIPTION = 'Описание не указано. Подробности могут быть в оригинале вакансии.';
const FAVORITE_ERROR = 'Не удалось сохранить. Попробуй ещё раз.';
const NETWORK_ERROR = 'Ошибка соединения с сервером. Попробуйте позже.';
const SERVER_ERROR = 'Сервер ответил с ошибкой. Попробуйте позже.';
const NO_INIT_DATA = 'Откройте это приложение через нашего бота @omwork_bot.';
const SUMMARY_LABEL = '✨ ИИ-сводка';
const SUMMARY_PREFIX = 'Что нужно знать: ';

const $ = (id) => document.getElementById(id);

let initData = '';
let options = null;
let requestSeq = 0;
let tab = 'feed';
const skippedVacancies = new Set();
let lastSkippedVacancy = null;
let currentFeedItems = [];
const pendingFavorites = new Set();
const SWIPE_EXIT_MS = 200;
let premium = false;
let toastTimer = 0;
let profile = null;
let onboardingOptions = null;
let onboardingShown = false;
const filters = { spheres: new Set(), remote: null, minSalary: null, location: null, stopWords: null };

class ApiError extends Error {
  constructor(status) {
    super('HTTP ' + status);
    this.status = status;
  }
}

class NetworkError extends Error {
  constructor() {
    super('network');
  }
}

function webApp() {
  return window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
}

function haptic() {
  const app = webApp();
  if (app && app.HapticFeedback) app.HapticFeedback.impactOccurred('light');
}

function showState(name) {
  STATES.forEach((state) => {
    $('state-' + state).hidden = state !== name;
  });
}

function openBot() {
  const app = webApp();
  if (app && typeof app.openTelegramLink === 'function') app.openTelegramLink(BOT_LINK);
  else window.open(BOT_LINK, '_blank', 'noopener');
}

function showError(message) {
  $('error-text').textContent = message;
  showState('error');
}

function errorText(error) {
  if (error instanceof ApiError && error.status === 401) {
    return 'Сессия устарела. Закрой шторку и открой её заново из чата.';
  }
  if (error instanceof ApiError && error.detail) return error.detail;
  if (error instanceof ApiError) return SERVER_ERROR;
  if (error && error.timedOut) return 'Запрос занял слишком много времени. Попробуйте ещё раз.';
  return NETWORK_ERROR;
}

async function call(path, body, method, timeout = REQUEST_TIMEOUT_MS) {
  const options = {
    method: method || (body ? 'POST' : 'GET'),
    headers: { Authorization: 'tma ' + initData },
    cache: 'no-store',
    signal: AbortSignal.timeout(timeout)
  };
  if (body) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(API_BASE + path, options);
  } catch (error) {
    const failure = new NetworkError();
    failure.timedOut = error && error.name === 'TimeoutError';
    throw failure;
  }
  if (!response.ok) {
    const error = new ApiError(response.status);
    if (path === MONITOR_PATH && [400, 429, 503].includes(response.status)) {
      const payload = await response.json().catch(() => null);
      if (typeof payload?.error === 'string') error.detail = payload.error;
    }
    if (path === '/api/profile/improve' && response.status === 503) {
      error.detail = 'ИИ сейчас недоступен. Попробуйте ещё раз позже.';
    }
    throw error;
  }
  try {
    return await response.json();
  } catch (error) {
    throw new ApiError(response.status);
  }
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

function directContactUrl(contact) {
  const { kind, url } = contact || {};
  if (typeof url !== 'string' || /[\s\x00-\x1f\x7f]/u.test(url) || url.includes('\\')) return null;
  if (kind === 'phone') return /^tel:\+?[0-9]{10,15}$/.test(url) ? url : null;
  if (!/^https:\/\/[a-z0-9.-]+(?:[/?#]|$)/i.test(url)) return null;
  try {
    const parsed = new URL(url);
    if (kind === 'hh' && /^(?:[a-z0-9-]+\.)*hh\.ru$/.test(parsed.hostname)) return parsed.href;
    if (kind === 'telegram' && parsed.hostname === 't.me' && !parsed.search && !parsed.hash
      && /^\/[a-z][a-z0-9_]{4,31}\/?$/i.test(parsed.pathname)) return parsed.href;
  } catch { /* Leave invalid contacts unlinked. */ }
  return null;
}

function buildDirectCard(item) {
  const card = $('direct-card-template').content.firstElementChild.cloneNode(true);
  card.querySelector('[data-title]').textContent = item.title || 'Вакансия без названия';
  card.querySelector('[data-company]').textContent = item.company || 'Работодатель не указан';
  const salary = card.querySelector('[data-salary]');
  const salaryText = typeof item.salary_text === 'string' ? item.salary_text.trim() : '';
  salary.textContent = salaryText || 'Зарплата не указана';
  salary.classList.toggle('is-unspecified', !salaryText);
  const date = card.querySelector('[data-date]');
  const publishedAt = typeof item.published_at === 'string' ? item.published_at : '';
  date.textContent = formatDate(publishedAt);
  date.hidden = !date.textContent;
  if (!date.hidden) date.dateTime = publishedAt.slice(0, 10);

  const href = directContactUrl(item.contact);
  if (!href) return card;
  const link = card.querySelector('[data-contact]');
  const kind = item.contact.kind;
  link.href = href;
  link.hidden = false;
  if (kind !== 'phone') {
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.addEventListener('click', (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const app = webApp();
      const method = kind === 'telegram' ? 'openTelegramLink' : 'openLink';
      if (typeof app?.[method] !== 'function') return;
      try {
        app[method](href);
        event.preventDefault();
      } catch { /* Let the validated anchor handle navigation. */ }
    });
  }
  return card;
}

function setFavoriteUi(button, on) {
  button.classList.toggle('is-on', on);
  button.setAttribute('aria-pressed', String(on));
  button.setAttribute('aria-label', on ? 'Убрать из избранного' : 'В избранное');
}

const APPLIED_ERROR = 'Не удалось сохранить отклик. Попробуй ещё раз.';

function setAppliedUi(button, on) {
  button.classList.toggle('is-on', on);
  button.setAttribute('aria-pressed', String(on));
  button.textContent = on ? 'Откликнулся ✓' : 'Откликнулся';
}

async function toggleApplied(item, card, button) {
  if (button.disabled) return;
  const next = !item.application;
  const seq = requestSeq;
  const isCurrent = () => seq === requestSeq && card.isConnected;
  const previous = item.application;
  item.application = next ? 'sent' : null;
  setAppliedUi(button, next);
  button.disabled = true;
  const path = '/api/applications/' + encodeURIComponent(item.key);
  try {
    await call(path, null, next ? 'POST' : 'DELETE');
    if (!isCurrent()) return;
    haptic();
    if (!next && tab === 'applications') {
      card.remove();
      syncListState();
    }
  } catch (error) {
    item.application = previous;
    setAppliedUi(button, Boolean(previous));
    if (isCurrent()) $('count').textContent = APPLIED_ERROR;
  } finally {
    button.disabled = false;
  }
}

async function toggleFavorite(item, card, button, { swipe = false } = {}) {
  if (button.disabled || pendingFavorites.has(item.key)) return false;
  pendingFavorites.add(item.key);
  const next = !item.is_favorite;
  const seq = requestSeq;
  const isCurrent = () => seq === requestSeq && card.isConnected;
  item.is_favorite = next;
  setFavoriteUi(button, next);
  button.disabled = true;
  const path = '/api/favorites/' + encodeURIComponent(item.key);
  try {
    await call(path, null, next ? 'POST' : 'DELETE');
    if (!isCurrent()) return true;
    haptic();
    if (!next && tab === 'favorites') {
      card.remove();
      syncListState();
    }
    return true;
  } catch (error) {
    item.is_favorite = !next;
    setFavoriteUi(button, !next);
    if (isCurrent() && !swipe) showToast(FAVORITE_ERROR);
    return false;
  } finally {
    pendingFavorites.delete(item.key);
    button.disabled = false;
  }
}

function buildCard(template, item, swipable = false) {
  const card = template.content.firstElementChild.cloneNode(true);
  const field = (name) => card.querySelector(`[data-field="${name}"]`);

  field('company').textContent = item.company || 'Работодатель не указан';
  field('title').textContent = item.title;
  field('remote').hidden = !item.is_remote;

  const salary = field('salary');
  const salaryText = formatSalary(item.salary || {});
  salary.textContent = salaryText || 'Зарплата не указана';
  salary.classList.toggle('is-unknown', !salaryText);

  field('meta').textContent = [item.city, formatDate(item.published_at)].filter(Boolean).join(' · ');
  card.querySelector('[data-detail="salary"]').textContent = salaryText || 'Не указана';
  card.querySelector('[data-detail="city"]').textContent = item.city || 'Не указан';
  card.querySelector('[data-detail="format"]').textContent = item.is_remote ? 'Удалённо' : 'Офис / не указано';
  card.querySelector('[data-detail="date"]').textContent = formatDate(item.published_at) || 'Не указана';
  const description = plainText(item.description);
  field('description').textContent = description || EMPTY_DESCRIPTION;
  field('description').classList.toggle('italic', !description);

  const link = field('link');
  const linkTop = field('link-top');
  const hasLink = isHttps(item.url);
  linkTop.parentElement.hidden = !hasLink || Boolean(description);
  link.hidden = !hasLink || !description;
  if (hasLink) {
    const anchor = description ? link : linkTop;
    anchor.hidden = false;
    anchor.href = item.url;
    anchor.addEventListener('click', (event) => {
      const app = webApp();
      if (app && typeof app.openLink === 'function') {
        event.preventDefault();
        app.openLink(item.url);
      }
    });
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

  const skip = card.querySelector('[data-skip]');
  skip.hidden = !swipable;
  if (swipable) skip.addEventListener('click', () => skipVacancy(item, card));

  const applied = card.querySelector('[data-applied]');
  setAppliedUi(applied, Boolean(item.application));
  applied.addEventListener('click', () => toggleApplied(item, card, applied));

  const favorite = card.querySelector('[data-favorite]');
  setFavoriteUi(favorite, Boolean(item.is_favorite));
  favorite.addEventListener('click', () => toggleFavorite(item, card, favorite));

  card.querySelectorAll('[data-lock]').forEach((icon) => {
    icon.hidden = premium;
  });
  if (swipable) {
    card.dataset.swipeCard = item.key;
    bindSwipe(card, item);
  }
  bindLetter(item, card, body);
  const summaryButton = card.querySelector('[data-summary]');
  summaryButton.hidden = !description;
  summaryButton.addEventListener('click', () => onSummaryClick(item, card));

  return card;
}

function syncListState() {
  const count = [...$('feed-list').children].filter((card) => !card.classList.contains('swipe-exiting')).length;
  $('feed-empty').hidden = count > 0;
  $('count').textContent = count
    ? `${count} ${plural(count, 'вакансия', 'вакансии', 'вакансий')}`
    : '';
}

function buildFeedItems(items, listTab) {
  const template = $('card-template');
  const visibleItems = items.filter((item) => listTab !== 'feed' || !skippedVacancies.has(item.key));
  return visibleItems.map((item) => {
    const card = item.source === 'direct' ? buildDirectCard(item) : buildCard(template, item, listTab === 'feed');
    card.dataset.feedKey = item.key;
    return card;
  });
}

function syncUndo() {
  $('undo-skip-wrap').hidden = tab !== 'feed' || !lastSkippedVacancy ||
    !currentFeedItems.some((item) => item.key === lastSkippedVacancy.key);
}

function announceSwipe(text) {
  showToast(text);
}

function activeFeedCard(card) {
  return tab === 'feed' && card.parentElement === $('feed-list') &&
    !$('feed-list').hasAttribute('aria-busy') && !$('state-feed').hidden;
}

function leaveFeedCard(card, direction) {
  card.classList.add('swipe-exiting', `swipe-out-${direction}`);
  card.inert = true;
  syncListState();
  const remove = () => {
    if (card.classList.contains('swipe-exiting')) card.remove();
  };
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) remove();
  else card.swipeExitTimer = window.setTimeout(remove, SWIPE_EXIT_MS);
}

function skipVacancy(item, card) {
  if (!activeFeedCard(card) || card.dataset.swipePending) return;
  card.dataset.swipePending = 'true';
  skippedVacancies.add(item.key);
  lastSkippedVacancy = { key: item.key, card };
  const restoreFocus = card.contains(document.activeElement);
  leaveFeedCard(card, 'left');
  syncUndo();
  if (restoreFocus) $('undo-skip').focus({ preventScroll: true });
  haptic();
  announceSwipe('Вакансия пропущена');
}

async function keepVacancy(item, card) {
  if (!activeFeedCard(card) || card.dataset.swipePending || pendingFavorites.has(item.key)) return;
  const favorite = card.querySelector('[data-favorite]');
  if (!favorite || favorite.disabled) return;
  const seq = requestSeq;
  card.dataset.swipePending = 'true';
  const alreadySaved = Boolean(item.is_favorite);
  const saved = alreadySaved || await toggleFavorite(item, card, favorite, { swipe: true });
  delete card.dataset.swipePending;
  if (seq !== requestSeq || !activeFeedCard(card)) return;
  if (!saved) {
    announceSwipe(FAVORITE_ERROR);
    return;
  }
  leaveFeedCard(card, 'right');
  if (alreadySaved) haptic();
  announceSwipe(alreadySaved ? 'Уже в избранном' : 'Добавлено в избранное');
}

function bindSwipe(card, item) {
  const surface = card.querySelector('.vacancy-summary');
  let gesture = null;
  surface.addEventListener('pointerdown', (event) => {
    if (!event.isPrimary || event.pointerType === 'mouse' || gesture ||
        !activeFeedCard(card) || card.dataset.swipePending ||
        card.querySelector('[data-toggle]').getAttribute('aria-expanded') === 'true') return;
    gesture = { id: event.pointerId, x: event.clientX, y: event.clientY, locked: false, width: card.offsetWidth };
    surface.setPointerCapture(event.pointerId);
  });

  const threshold = () => Math.min(115, Math.max(64, gesture.width * .25));
  const reset = () => {
    const id = gesture.id;
    gesture = null;
    card.classList.remove('is-dragging');
    card.style.transform = '';
    card.style.removeProperty('--swipe-progress');
    delete card.dataset.swipeDirection;
    if (surface.hasPointerCapture(id)) surface.releasePointerCapture(id);
  };
  surface.addEventListener('pointermove', (event) => {
    if (event.pointerId !== gesture?.id) return;
    const dx = event.clientX - gesture.x;
    const dy = event.clientY - gesture.y;
    if (!gesture.locked) {
      if (Math.max(Math.abs(dx), Math.abs(dy)) < 9) return;
      if (Math.abs(dx) < Math.abs(dy) * 1.3) { reset(); return; }
      gesture.locked = true;
      card.classList.add('is-dragging');
    }
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const offset = Math.max(-gesture.width, Math.min(gesture.width, dx));
    if (!reduced) card.style.transform = `translateX(${offset}px) rotate(${Math.max(-8, Math.min(8, offset / 18))}deg)`;
    card.dataset.swipeDirection = dx < 0 ? 'left' : 'right';
    card.style.setProperty('--swipe-progress', Math.min(1, Math.abs(dx) / threshold()));
  });
  surface.addEventListener('pointerup', (event) => {
    if (event.pointerId !== gesture?.id) return;
    const dx = event.clientX - gesture.x;
    const commit = gesture.locked && Math.abs(dx) >= threshold();
    reset();
    if (commit && dx < 0) skipVacancy(item, card);
    if (commit && dx > 0) keepVacancy(item, card);
  });
  for (const type of ['pointercancel', 'lostpointercapture']) {
    surface.addEventListener(type, (event) => {
      if (event.pointerId === gesture?.id) reset();
    });
  }
}

function undoSkip() {
  const list = $('feed-list');
  if (!lastSkippedVacancy || tab !== 'feed' || list.hasAttribute('aria-busy')) return;
  const { key, card } = lastSkippedVacancy;
  const index = currentFeedItems.findIndex((item) => item.key === key);
  if (index < 0) return;
  const restoreFocus = document.activeElement === $('undo-skip');
  skippedVacancies.delete(key);
  lastSkippedVacancy = null;
  syncUndo();
  let restored = card;
  if (card.parentElement === list) {
    window.clearTimeout(card.swipeExitTimer);
    card.classList.remove('swipe-exiting', 'swipe-out-left');
    delete card.dataset.swipePending;
    card.inert = false;
  } else {
    restored = buildCard($('card-template'), currentFeedItems[index], true);
    const later = new Set(currentFeedItems.slice(index + 1).map((item) => item.key));
    const next = [...list.children].find((child) => later.has(child.dataset.feedKey));
    restored.dataset.feedKey = key;
    list.insertBefore(restored, next || null);
  }
  syncListState();
  if (restoreFocus) restored.querySelector('[data-skip]').focus({ preventScroll: true });
  announceSwipe('Вакансия возвращена');
}

function renderList(items, listTab) {
  currentFeedItems = listTab === 'feed' ? items : [];
  const cards = buildFeedItems(items, listTab);
  $('feed-list').replaceChildren(...cards);
  $('feed-gesture-hint').hidden = !cards.some((card) => card.dataset.swipeCard);
  syncUndo();
  const favoritesTab = listTab === 'favorites';
  const directTab = listTab === 'direct';
  $('feed-empty-title').textContent = directTab ? 'Пока нет прямых вакансий.'
    : favoritesTab ? 'В избранном пока пусто' : 'Ничего не нашлось';
  $('feed-empty-text').textContent = directTab ? 'Но вы можете стать первым работодателем! Напишите /hire в боте'
    : favoritesTab ? 'Нажми сердечко на вакансии в ленте, и она появится здесь.'
    : 'Сними часть фильтров или поменяй настройки в боте.';
  $('reset-filters').hidden = listTab !== 'feed';
  syncListState();
  showState('feed');
}

const APPLICATION_STATUSES = [
  { key: 'sent', label: 'Отправлен' },
  { key: 'interview', label: 'Собеседование' },
  { key: 'closed', label: 'Закрыт' }
];
const APPLICATION_ERROR = 'Не удалось сохранить. Попробуй ещё раз.';

function buildApplicationCard(item) {
  const vacancy = item.vacancy || {};
  const card = document.createElement('article');
  card.className = 'overflow-hidden rounded-3xl border border-slate-200 bg-white p-5 shadow-sm dark:border-white/5 dark:bg-zinc-900';

  const company = document.createElement('p');
  company.className = 'truncate text-sm font-medium text-slate-500 dark:text-zinc-400';
  company.textContent = vacancy.company || 'Работодатель не указан';

  const title = document.createElement('h3');
  title.className = 'mt-1 text-lg font-bold leading-snug tracking-tight';
  title.textContent = vacancy.title || 'Вакансия';

  const salaryText = formatSalary(vacancy.salary || {});
  const meta = document.createElement('p');
  meta.className = 'mt-1 text-sm text-slate-500 dark:text-zinc-400';
  meta.textContent = [salaryText, vacancy.city].filter(Boolean).join(' · ');

  const statusRow = document.createElement('div');
  statusRow.className = 'mt-4 grid grid-cols-3 gap-1 rounded-2xl bg-slate-100 p-1 dark:bg-white/5';
  const buttons = APPLICATION_STATUSES.map((status) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = status.label;
    button.dataset.status = status.key;
    button.className = 'rounded-xl py-2 text-xs font-semibold transition active:scale-95';
    button.addEventListener('click', () => changeApplication(item, card, status.key));
    statusRow.append(button);
    return button;
  });
  paintStatus(buttons, item.status);

  const foot = document.createElement('div');
  foot.className = 'mt-3 flex items-center justify-between gap-3 text-xs text-slate-500 dark:text-zinc-500';
  const reminder = document.createElement('span');
  reminder.dataset.reminder = '';
  reminder.textContent = item.status === 'sent' && item.remind_at
    ? `Напомню ${formatDate(item.remind_at)}`
    : '';
  const remove = document.createElement('button');
  remove.type = 'button';
  remove.textContent = 'Убрать';
  remove.className = 'font-semibold text-slate-500 underline-offset-2 hover:underline dark:text-zinc-400';
  remove.addEventListener('click', () => removeApplication(item, card));
  foot.append(reminder, remove);

  if (isHttps(vacancy.url)) {
    const link = document.createElement('a');
    link.href = vacancy.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.className = 'mt-4 flex items-center justify-center rounded-2xl bg-slate-100 py-3 text-sm font-bold text-slate-800 ring-1 ring-slate-200 dark:bg-white/5 dark:text-zinc-100 dark:ring-white/10';
    link.textContent = 'Открыть вакансию';
    link.addEventListener('click', (event) => {
      const app = webApp();
      if (app && typeof app.openLink === 'function') {
        event.preventDefault();
        app.openLink(vacancy.url);
      }
    });
    card.append(company, title, meta, statusRow, foot, link);
  } else {
    card.append(company, title, meta, statusRow, foot);
  }
  return card;
}

function paintStatus(buttons, status) {
  buttons.forEach((button) => {
    const on = button.dataset.status === status;
    button.classList.toggle('bg-white', on);
    button.classList.toggle('shadow-sm', on);
    button.classList.toggle('text-slate-900', on);
    button.classList.toggle('text-slate-500', !on);
    button.setAttribute('aria-pressed', String(on));
  });
}

async function changeApplication(item, card, status) {
  if (item.status === status) return;
  const previous = item.status;
  item.status = status;
  paintStatus([...card.querySelectorAll('[data-status]')], status);
  const reminder = card.querySelector('[data-reminder]');
  if (reminder) reminder.textContent = '';
  try {
    const data = await call('/api/applications/' + encodeURIComponent(item.vacancy.key), { status }, 'PATCH');
    if (card.isConnected && data.remind_at) {
      item.remind_at = data.remind_at;
      reminder.textContent = `Напомню ${formatDate(data.remind_at)}`;
    }
    haptic();
  } catch (error) {
    item.status = previous;
    paintStatus([...card.querySelectorAll('[data-status]')], previous);
    if (card.isConnected) $('count').textContent = APPLICATION_ERROR;
  }
}

async function removeApplication(item, card) {
  try {
    await call('/api/applications/' + encodeURIComponent(item.vacancy.key), null, 'DELETE');
    card.remove();
    syncListState();
    haptic();
  } catch (error) {
    $('count').textContent = APPLICATION_ERROR;
  }
}

function renderApplications(items) {
  $('feed-list').replaceChildren(...items.map(buildApplicationCard));
  $('feed-empty-title').textContent = 'Откликов пока нет';
  $('feed-empty-text').textContent = 'Нажмите «Откликнулся» на вакансии в ленте, и она появится здесь. Напомним, если не будет ответа.';
  $('reset-filters').hidden = true;
  syncListState();
  showState('feed');
}

function hasActiveFilters() {
  return filters.spheres.size > 0 || filters.remote !== null || filters.minSalary !== null
    || filters.location !== null || filters.stopWords !== null;
}

function loadPath(listTab) {
  if (listTab === 'favorites') return '/api/favorites';
  if (listTab === 'applications') return '/api/applications';
  return feedPath(listTab);
}

function feedPath(listTab = tab) {
  if (listTab === 'direct') return '/api/vacancies?source=direct';
  const params = new URLSearchParams();
  if (filters.spheres.size) params.set('sphere', [...filters.spheres].join(','));
  if (filters.remote !== null) params.set('remote', String(filters.remote));
  if (filters.minSalary !== null) params.set('min_salary', String(filters.minSalary));
  if (filters.location !== null) params.set('location', filters.location);
  if (filters.stopWords !== null) params.set('stop_word', filters.stopWords.join(','));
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
    loadList();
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
    makeChip('remote:false', 'Офис', () => toggleRemote(false))
  ];
  if (options.salary_choices?.length) items.push(divider());
  (options.salary_choices || []).forEach((value) => {
    items.push(makeChip('salary:' + value, salaryLabel(value), () => {
      filters.minSalary = filters.minSalary === value ? null : value;
    }));
  });
  if (options.spheres?.length) items.push(divider());
  (options.spheres || []).forEach((sphere) => {
    items.push(makeChip('sphere:' + sphere.key, sphere.label, () => {
      if (!filters.spheres.delete(sphere.key)) filters.spheres.add(sphere.key);
    }));
  });
  items.push(makeChip('reset', 'Сбросить', resetFilters, 'chip-reset'));

  $('filters').replaceChildren(...items);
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

const FREELANCE_CATEGORY_LABELS = {
  texts: '✍️ Тексты и переводы',
  design: '🎨 Дизайн',
  dev: '💻 Сайты, боты и код',
  smm: '📱 Соцсети и реклама',
  other: '📦 Другое',
};
const FREELANCE_STORE = { chosen: new Set(), onboarded: false };

function showFreelance() {
  showState('freelance');
  loadFreelance();
}

async function loadFreelance() {
  const seq = ++requestSeq;
  try {
    const data = await call('/api/freelance');
    if (seq !== requestSeq || tab !== 'freelance') return;
    FREELANCE_STORE.onboarded = Boolean(data.onboarded);
    FREELANCE_STORE.chosen = new Set(data.categories || []);
    renderFreelance(data);
  } catch (error) {
    if (seq === requestSeq) showError(errorText(error));
  }
}

function renderFreelanceCats() {
  const wrap = $('freelance-cats');
  wrap.replaceChildren();
  Object.entries(FREELANCE_CATEGORY_LABELS).forEach(([key, label]) => {
    const chosen = FREELANCE_STORE.chosen.has(key);
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.setAttribute('aria-pressed', String(chosen));
    chip.textContent = (chosen ? '✅ ' : '⬜ ') + label;
    chip.className = 'rounded-2xl px-4 py-2.5 text-sm font-semibold ring-1 transition active:scale-[0.98] '
      + (chosen
        ? 'bg-slate-900 text-white ring-slate-900 dark:bg-white dark:text-ink dark:ring-white'
        : 'bg-slate-100 text-slate-700 ring-transparent dark:bg-white/5 dark:text-zinc-200');
    chip.addEventListener('click', () => {
      if (FREELANCE_STORE.chosen.has(key)) FREELANCE_STORE.chosen.delete(key);
      else FREELANCE_STORE.chosen.add(key);
      haptic();
      renderFreelanceCats();
    });
    wrap.append(chip);
  });
}

function renderFreelance(data) {
  const onboarding = !data.onboarded;
  $('freelance-welcome').hidden = !onboarding;
  $('freelance-toolbar').hidden = onboarding;
  if (onboarding) {
    renderFreelanceCats();
    return;
  }
  const items = data.items || [];
  const wanted = FREELANCE_STORE.chosen;
  const visible = wanted.size
    ? items.filter((item) => wanted.has(item.freelance_category))
    : items;
  $('freelance-count').textContent = `${visible.length} ${plural(visible.length, 'заказ', 'заказа', 'заказов')}`;
  const list = $('freelance-list');
  list.replaceChildren(...visible.map(buildFreelanceCard));
  $('freelance-empty').hidden = visible.length > 0;
}

function buildFreelanceCard(item) {
  const card = document.createElement('article');
  card.className = 'overflow-hidden rounded-3xl border border-slate-200 bg-white p-5 shadow-sm dark:border-white/5 dark:bg-zinc-900';

  const tag = document.createElement('p');
  tag.className = 'text-xs font-semibold uppercase tracking-wide text-slate-400 dark:text-zinc-500';
  tag.textContent = FREELANCE_CATEGORY_LABELS[item.freelance_category] || 'Заказ';

  const title = document.createElement('h3');
  title.className = 'mt-1.5 text-lg font-bold leading-snug tracking-tight';
  title.textContent = item.title || 'Заказ';

  const meta = document.createElement('p');
  meta.className = 'mt-1.5 text-sm font-bold text-emerald-600 dark:text-emerald-400';
  const salaryText = formatSalary(item.salary || {});
  meta.textContent = salaryText || 'Бюджет не указан';

  const date = document.createElement('p');
  date.className = 'mt-1 text-xs text-slate-500 dark:text-zinc-500';
  date.textContent = [item.company, formatDate(item.published_at)].filter(Boolean).join(' · ');

  const description = plainText(item.description);
  let snippet = null;
  if (description) {
    snippet = document.createElement('p');
    snippet.className = 'mt-3 text-sm leading-relaxed text-slate-600 dark:text-zinc-300';
    snippet.textContent = description.length > 220 ? description.slice(0, 219) + '…' : description;
  }

  const open = document.createElement('a');
  open.className = 'mt-4 flex items-center justify-center gap-2 rounded-2xl bg-gradient-to-r from-accent to-accent-soft py-3.5 text-[15px] font-bold text-white shadow-lg shadow-accent/30 ring-1 ring-white/20 transition active:scale-[0.98]';
  open.href = isHttps(item.url) ? item.url : '#';
  if (!isHttps(item.url)) { open.removeAttribute('href'); open.setAttribute('aria-disabled', 'true'); }
  open.innerHTML = '<span>Открыть заказ</span>';
  open.addEventListener('click', (event) => {
    if (!isHttps(item.url)) { event.preventDefault(); return; }
    const app = webApp();
    if (app && typeof app.openLink === 'function') {
      event.preventDefault();
      app.openLink(item.url);
    }
  });

  card.append(tag, title, meta, date);
  if (snippet) card.append(snippet);
  card.append(open);
  return card;
}

function syncTabs() {
  document.querySelectorAll('[data-tab]').forEach((button) => {
    const on = button.dataset.tab === (tab === 'analytics' || tab === 'monitor' ? 'profile' : tab);
    button.classList.toggle('is-active', on);
    if (on) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  $('tabs').hidden = !onboardingShown;
  $('filters').hidden = !options || tab !== 'feed';
  $('premium-banner').hidden = premium || tab === 'direct';
}

function renderPremium(isPremium) {
  premium = Boolean(isPremium);
  $('premium-title').textContent = premium ? 'Premium активен' : 'Premium';
  $('premium-text').textContent = premium
    ? 'Ты видишь новые вакансии первым, как и положено.'
    : 'Новые вакансии видишь первым: на 2 часа раньше остальных.';
  $('premium-buy').hidden = premium;
  $('premium-active').hidden = !premium;
  $('premium-buy').textContent = PREMIUM_PRICE;
  $('premium-banner').hidden = premium || tab === 'direct';
  $('analytics-premium').hidden = premium;
  document.querySelectorAll('[data-lock]').forEach((icon) => {
    icon.hidden = premium;
  });
}

function showProfile() {
  $('open-monitor').hidden = !monitorAllowed;
  renderPremium(premium);
  renderSettingsSummary();
  showState('profile');
  loadReferrals();
  loadCandidate();
  loadSavedSearches();
  syncThemeSwitch();
}

function syncThemeSwitch() {
  const mode = readThemeMode() || 'system';
  document.querySelectorAll('.theme-option').forEach((button) => {
    const on = button.dataset.theme === mode;
    button.classList.toggle('is-active', on);
    button.setAttribute('aria-checked', String(on));
  });
}

function onSystemThemeChange() {
  if ((readThemeMode() || 'system') !== 'system') return;
  applyScheme();
  if (salaryChart) renderSalaryChart();
}

function setTheme(mode) {
  try {
    localStorage.setItem(THEME_KEY, mode);
  } catch (error) {
    showToast('Тему не удалось сохранить: хранилище недоступно.');
  }
  haptic();
  applyScheme();
  syncThemeSwitch();
  if (salaryChart) renderSalaryChart();
}

let referralLink = null;

function renderReferrals(data) {
  referralLink = data.link || null;
  const days = data.reward_days;
  $('referral-text').textContent = `За каждого друга, который пройдёт настройку, — +${days} дней Premium.`;
  $('referral-stats').textContent = `Вы пригласили: ${data.invited} друзей. Premium активен до: ${data.premium_until || 'не активен'}`;
  $('referral-stats').hidden = false;
  $('referral-share').hidden = !referralLink;
  $('referral-error').hidden = true;
}

async function loadReferrals() {
  try {
    renderReferrals(await call('/api/referrals'));
  } catch (error) {
    $('referral-error').textContent = errorText(error);
    $('referral-error').hidden = false;
  }
}

function shareReferral() {
  if (!referralLink) return;
  haptic();
  const text = 'Ищу работу без опыта в Омске — здесь собирают вакансии. Заходи:';
  const share = `https://t.me/share/url?url=${encodeURIComponent(referralLink)}&text=${encodeURIComponent(text)}`;
  const app = webApp();
  if (app && typeof app.openTelegramLink === 'function') app.openTelegramLink(share);
  else window.open(share, '_blank', 'noopener');
}

function showToast(text) {
  const toast = $('toast');
  toast.textContent = text;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toast.hidden = true;
  }, TOAST_MS);
}

const PROFILE_FIELDS = ['skills', 'experience', 'education'];
let candidate = null;
let profileOpener = null;

function profileFilled() {
  return candidate !== null && PROFILE_FIELDS.some((field) => candidate[field].trim() !== '');
}

function fillProfileForm(data) {
  PROFILE_FIELDS.forEach((field) => {
    $('profile-' + field).value = data[field] || '';
  });
}

async function loadCandidate() {
  try {
    const data = await call('/api/profile');
    candidate = data.profile;
    fillProfileForm(candidate);
  } catch (error) {
    candidate = null;
  }
}

let profileBeforeImprove = null;

function hideImproveReview() {
  profileBeforeImprove = null;
  $('profile-improve-review').hidden = true;
}

async function improveCandidate() {
  const improve = $('profile-improve');
  const error = $('profile-error');
  error.hidden = true;
  const body = {};
  PROFILE_FIELDS.forEach((field) => {
    body[field] = $('profile-' + field).value.trim();
  });
  if (!body.skills && !body.experience) {
    error.textContent = 'Сначала заполните навыки или опыт.';
    error.hidden = false;
    return;
  }
  improve.disabled = true;
  improve.textContent = 'ИИ пишет…';
  try {
    const data = await call('/api/profile/improve', body, 'POST', LETTER_TIMEOUT_MS);
    profileBeforeImprove = Object.fromEntries(PROFILE_FIELDS.map((field) => [field, $('profile-' + field).value]));
    fillProfileForm(data.profile);
    $('profile-improve-review').hidden = false;
    haptic();
  } catch (failure) {
    error.textContent = failure instanceof ApiError && failure.status === 400
      ? (failure.detail || 'Проверьте навыки и опыт профиля.')
      : errorText(failure);
    error.hidden = false;
  } finally {
    improve.disabled = false;
    improve.textContent = '✨ Улучшить с ИИ';
  }
}

function undoImprove() {
  if (profileBeforeImprove) fillProfileForm(profileBeforeImprove);
  hideImproveReview();
}

async function saveCandidate(event) {
  event.preventDefault();
  const save = $('profile-save');
  const error = $('profile-error');
  error.hidden = true;
  save.disabled = true;
  const body = {};
  PROFILE_FIELDS.forEach((field) => {
    body[field] = $('profile-' + field).value.trim();
  });
  try {
    const data = await call('/api/profile', body, 'POST');
    candidate = data.profile;
    fillProfileForm(candidate);
    hideImproveReview();
    haptic();
    showToast('Профиль сохранен');
  } catch (failure) {
    error.textContent = failure instanceof ApiError && failure.status === 404
      ? 'Сначала пройдите настройку в боте.'
      : errorText(failure);
    error.hidden = false;
  } finally {
    save.disabled = false;
  }
}

function openProfileModal(opener = document.activeElement) {
  if (!$('profile-modal').hidden) return;
  haptic();
  profileOpener = opener;
  $('profile-modal').hidden = false;
  $('app-shell').inert = true;
  $('profile-modal-go').focus();
}

function closeProfileModal() {
  $('profile-modal').hidden = true;
  $('app-shell').inert = false;
  if (profileOpener?.isConnected) profileOpener.focus({ preventScroll: true });
  profileOpener = null;
}

function goToProfileFromModal() {
  closeProfileModal();
  switchTab('profile');
  $('profile-skills').focus({ preventScroll: true });
}

let premiumOpener = null;

function openPremiumModal(opener = document.activeElement) {
  if (!$('premium-modal').hidden) return;
  haptic();
  premiumOpener = opener;
  $('premium-modal').hidden = false;
  $('app-shell').inert = true;
  $('modal-pay').focus();
}

function closePremiumModal() {
  $('premium-modal').hidden = true;
  $('app-shell').inert = false;
  if (premiumOpener?.isConnected) premiumOpener.focus({ preventScroll: true });
  premiumOpener = null;
}

async function buyPremium(event) {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const data = await call('/api/premium/checkout', {});
    const app = webApp();
    if (app && typeof app.openLink === 'function') app.openLink(data.url);
    else window.open(data.url, '_blank', 'noopener');
  } catch (error) {
    showToast(error instanceof ApiError && error.status === 503 ? 'Оплата пока не подключена' : PAYMENT_ERROR);
  } finally {
    button.disabled = false;
  }
}

function premiumDenied(error) {
  return error instanceof ApiError && error.status === 403;
}

let salaryChart = null;
let salaryData = null;

function chartPalette() {
  const dark = document.documentElement.classList.contains('dark');
  return {
    fill: dark ? 'rgba(56, 189, 248, 0.55)' : 'rgba(36, 129, 204, 0.75)',
    border: dark ? '#38bdf8' : '#2481cc',
    text: dark ? '#d4d4d8' : '#334155',
    grid: dark ? 'rgba(255, 255, 255, 0.08)' : 'rgba(15, 23, 42, 0.08)'
  };
}

const formatNumber = (value) => Number(value).toLocaleString('ru-RU');

function sphereLabel(label) {
  return label.replace(/^[\p{Extended_Pictographic}️‍]+\s*/u, '');
}

function renderSalaryChart() {
  if (salaryChart) salaryChart.destroy();
  salaryChart = null;
  const rows = salaryData?.items || [];
  $('analytics-chart-wrap').hidden = !window.Chart || !rows.length;
  if (!rows.length || !window.Chart) return;

  const palette = chartPalette();
  const canvas = $('salary-chart');
  const labels = rows.map((row) => sphereLabel(row.label));
  const font = { size: 12, family: window.Chart.defaults.font.family };
  const ctx = canvas.getContext('2d');
  ctx.save();
  ctx.font = `${font.size}px ${font.family}`;
  const words = labels.map((label) => label.split(/\s+/u));
  const labelWidth = Math.ceil(Math.max(80, ...words.flat().map((word) => ctx.measureText(word).width)));
  const tickLabels = words.map((parts) => {
    const lines = [];
    for (const word of parts) {
      const last = lines.length - 1;
      const next = last >= 0 ? `${lines[last]} ${word}` : word;
      if (last >= 0 && ctx.measureText(next).width <= labelWidth) lines[last] = next;
      else lines.push(word);
    }
    return lines;
  });
  ctx.restore();
  // Leave room for the ruble scale; scroll the chart rather than splitting words.
  $('salary-chart-size').style.minWidth = `${90 + (labelWidth + 10) * rows.length}px`;
  const chart = new window.Chart(canvas, {
    type: 'bar',
    data: {
      labels,
      datasets: [{
        label: 'Средняя зарплата, ₽',
        data: rows.map((row) => row.average),
        backgroundColor: palette.fill,
        borderColor: palette.border,
        borderWidth: 1.5,
        borderRadius: 6,
        maxBarThickness: 36
      }]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 280 },
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: {
          label: (ctx) => `${formatNumber(ctx.parsed.y)} ₽ · ${formatNumber(rows[ctx.dataIndex].count)} вак.`
        } }
      },
      scales: {
        x: { ticks: {
          color: palette.text, maxRotation: 0, autoSkip: false, font,
          callback: (value) => tickLabels[value]
        }, grid: { display: false } },
        y: { beginAtZero: true, ticks: { color: palette.text, callback: (v) => `${formatNumber(v / 1000)} тыс. ₽` }, grid: { color: palette.grid } }
      }
    }
  });
  salaryChart = chart;
}

function renderSalaryDetails() {
  const rows = salaryData?.items || [];
  const hasData = rows.length > 0;
  for (const id of ['sample', 'leader', 'method', 'values']) $('analytics-' + id).hidden = !hasData;
  $('analytics-empty').hidden = !salaryData || hasData;
  $('analytics-values').replaceChildren();
  if (!hasData) return;
  const count = salaryData.total_count ?? rows.reduce((total, row) => total + row.count, 0);
  $('analytics-sample').textContent = `В расчёте: ${formatNumber(count)} ${plural(count, 'вакансия', 'вакансии', 'вакансий')}`;
  const highest = Math.max(...rows.map((row) => row.average));
  const leaders = rows.filter((row) => row.average === highest).map((row) => `«${sphereLabel(row.label)}»`);
  $('analytics-leader').textContent = leaders.length === 1
    ? `В сфере ${leaders[0]} сейчас самые высокие зарплаты — в среднем ${formatNumber(highest)} ₽.`
    : `Самая высокая средняя зарплата — ${formatNumber(highest)} ₽. Сферы: ${leaders.join(', ')}.`;
  for (const row of rows) {
    const entry = document.createElement('li');
    entry.textContent = `${sphereLabel(row.label)} — ${formatNumber(row.average)} ₽ · ${formatNumber(row.count)} вак.`;
    $('analytics-values').append(entry);
  }
}

const KEYWORD_DELAY_MS = 450;
const KEYWORD_MIN_SAMPLE = 3;
let keywordTimer = 0;
let keywordQuery = '';

function renderKeywordResult(data) {
  const box = $('analytics-keyword-result');
  box.hidden = !data;
  if (!data) return;
  const word = data.keyword;
  if (!data.sufficient) {
    box.textContent = data.found >= 1 || data.with_salary >= 1
      ? `По запросу «${word}» найдено ${formatNumber(data.found)} ${plural(data.found, 'вакансия', 'вакансии', 'вакансий')}. Слишком мало данных для точной статистики по этой профессии`
      : `По запросу «${word}» вакансий не найдено. Попробуйте другое слово`;
    return;
  }
  box.textContent = `По запросу «${word}» найдено ${formatNumber(data.found)} ${plural(data.found, 'вакансия', 'вакансии', 'вакансий')}. Медианная зарплата: ${formatNumber(data.median)} ₽`;
}

function renderKeywordChart(data) {
  if (salaryChart) salaryChart.destroy();
  salaryChart = null;
  $('analytics-chart-wrap').hidden = true;
  $('analytics-values').replaceChildren();
  for (const id of ['sample', 'leader', 'method', 'values']) $('analytics-' + id).hidden = true;
  $('analytics-empty').hidden = true;
  if (!data) return;
  if (data.sufficient) {
    $('analytics-sample').textContent = `Средняя зарплата: ${formatNumber(data.average)} ₽ · С зарплатой: ${formatNumber(data.with_salary)} ${plural(data.with_salary, 'вакансия', 'вакансии', 'вакансий')}`;
    $('analytics-sample').hidden = false;
  }
}

async function loadKeyword(keyword) {
  const seq = ++requestSeq;
  $('analytics-error').hidden = true;
  $('analytics-loading').hidden = false;
  try {
    const path = keyword ? `/api/analytics/salaries?keyword=${encodeURIComponent(keyword)}` : '/api/analytics/salaries';
    const data = await call(path);
    if (seq !== requestSeq) return;
    if (keyword) {
      renderKeywordChart(data);
      renderKeywordResult(data);
    } else {
      salaryData = data;
      renderKeywordResult(null);
      renderSalaryDetails();
      renderSalaryChart();
    }
  } catch (error) {
    if (seq !== requestSeq) return;
    $('analytics-error').textContent = errorText(error);
    $('analytics-error').hidden = false;
  } finally {
    if (seq === requestSeq) $('analytics-loading').hidden = true;
  }
}

function onKeywordInput() {
  clearTimeout(keywordTimer);
  keywordTimer = setTimeout(() => {
    const keyword = $('analytics-search').value.trim().replace(/\s+/g, ' ');
    if (keyword === keywordQuery) return;
    keywordQuery = keyword;
    if (!keyword) {
      renderKeywordResult(null);
      renderKeywordChart(null);
      if (salaryData) {
        renderSalaryDetails();
        renderSalaryChart();
      } else {
        loadKeyword('');
      }
      return;
    }
    loadKeyword(keyword);
  }, KEYWORD_DELAY_MS);
}

async function showAnalytics() {
  const seq = ++requestSeq;
  showState('analytics');
  salaryData = null;
  keywordQuery = '';
  $('analytics-search').value = '';
  renderKeywordResult(null);
  renderSalaryDetails();
  renderSalaryChart();
  $('analytics-error').hidden = true;
  $('analytics-loading').hidden = false;
  try {
    const data = await call('/api/analytics/salaries');
    if (seq !== requestSeq) return;
    salaryData = data;
    renderSalaryDetails();
    renderSalaryChart();
  } catch (error) {
    if (seq !== requestSeq) return;
    if (premiumDenied(error)) {
      renderPremium(false);
      switchTab('profile');
      openPremiumModal($('open-analytics'));
      return;
    }
    $('analytics-error').textContent = errorText(error);
    $('analytics-error').hidden = false;
  } finally {
    if (seq === requestSeq) $('analytics-loading').hidden = true;
  }
}

function onSummaryClick(item, card) {
  if (!premium) {
    openPremiumModal();
    return;
  }
  haptic();
  const box = card.querySelector('[data-summary-text]');
  box.textContent = 'Читаем вакансию…';
  box.className = 'rounded-2xl bg-slate-50 p-4 text-sm leading-relaxed text-slate-600 dark:bg-white/5 dark:text-zinc-300';
  box.hidden = false;
  call('/api/vacancy_summary', { vacancy_id: item.key })
    .then((data) => {
      box.textContent = data.summary || '';
    })
    .catch((error) => {
      box.textContent = errorText(error);
      box.className = 'rounded-2xl bg-rose-50 p-4 text-sm leading-relaxed text-rose-600 dark:bg-rose-500/10 dark:text-rose-400';
    });
}

let letterPanelId = 0;

function bindLetter(item, card, collapse) {
  const get = (name) => card.querySelector(`[data-letter${name ? '-' + name : ''}]`);
  const action = get('');
  const label = get('label');
  const panel = get('panel');
  const loading = get('loading');
  const text = get('text');
  const copy = get('copy');
  const status = get('status');
  const failure = get('error');
  const initialLabel = label.textContent;
  let busy = false;
  let copyTimer;
  panel.id = `cover-letter-${++letterPanelId}`;
  action.setAttribute('aria-controls', panel.id);
  const isOpen = () => action.getAttribute('aria-expanded') === 'true';
  const setOpen = (open) => {
    panel.style.maxHeight = `${panel.getBoundingClientRect().height}px`;
    action.setAttribute('aria-expanded', String(open));
    panel.inert = !open;
    panel.classList.toggle('is-open', open);
    // Commit the starting height before transitioning to the measured content height.
    void panel.offsetHeight;
    const target = open ? panel.scrollHeight : 0;
    panel.style.maxHeight = `${target}px`;
    if (open && (Math.abs(panel.getBoundingClientRect().height - target) < 1
      || window.matchMedia('(prefers-reduced-motion: reduce)').matches)) {
      panel.style.maxHeight = 'none';
    }
  };
  panel.addEventListener('transitionend', (event) => {
    if (event.target === panel && event.propertyName === 'max-height' && isOpen()) {
      panel.style.maxHeight = 'none';
    }
  });
  const updateLabel = () => {
    label.textContent = busy ? 'Готовим письмо…' : text.hidden
      ? (failure.hidden ? initialLabel : 'Повторить генерацию письма')
      : (isOpen() ? 'Свернуть письмо' : 'Развернуть письмо');
  };
  action.addEventListener('click', async () => {
    if (!premium) return openPremiumModal(action);
    if (busy) return;
    if (text.hidden && !profileFilled()) return openProfileModal(action);
    if (!text.hidden) {
      setOpen(!isOpen());
      updateLabel();
      return;
    }
    haptic();
    busy = true;
    action.setAttribute('aria-disabled', 'true');
    failure.hidden = true;
    loading.hidden = false;
    setOpen(true);
    updateLabel();
    try {
      const data = await call('/api/generate_cover_letter', { vacancy_id: item.key }, 'POST', LETTER_TIMEOUT_MS);
      if (!card.isConnected) return;
      if (typeof data.letter !== 'string' || !data.letter.trim()) throw new ApiError(502);
      text.textContent = data.letter;
      text.hidden = false;
      copy.hidden = false;
    } catch (error) {
      if (!card.isConnected) return;
      if (premiumDenied(error)) {
        renderPremium(false);
        setOpen(false);
        if (!collapse.inert && !$('state-feed').hidden && $('onboarding').hidden) openPremiumModal(action);
        return;
      }
      failure.textContent = errorText(error);
      failure.hidden = false;
    } finally {
      busy = false;
      action.removeAttribute('aria-disabled');
      loading.hidden = true;
      if (card.isConnected && isOpen()) setOpen(true);
      updateLabel();
    }
  });
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(text.textContent);
      if (!card.isConnected) return;
      clearTimeout(copyTimer);
      copy.textContent = '✅ Скопировано!';
      status.textContent = 'Письмо скопировано';
      copyTimer = setTimeout(() => {
        copy.textContent = '📋 Скопировать';
        status.textContent = '';
      }, 2000);
    } catch {
      if (card.isConnected) showToast('Не удалось скопировать. Выдели текст вручную.');
    }
  });
}

const MONITOR_TIMEOUT_MS = 35000;
const MONITOR_HANDLE = /^[a-z][a-z0-9_]{0,31}$/i;
const MONITOR_POST = /^https:\/\/t\.me\/([a-z][a-z0-9_]{0,31})\/([1-9][0-9]{0,9})(?:\?comment=([1-9][0-9]{0,9}))?$/i;
const MONITOR_SOURCE_HINT = 'Укажите @группу или ссылку вида https://t.me/channel/123.';
const MONITOR_LOOKUP_HINT = {
  search: 'Введите запрос, чтобы найти публичные группы.',
  recent: MONITOR_SOURCE_HINT
};
let monitorAllowed = false;
let monitor = null;
let monitorWriting = false;

function monitorPost(value) {
  if (typeof value !== 'string' || value !== value.trim()) return null;
  const match = MONITOR_POST.exec(value);
  if (!match || Number(match[2]) > 2147483647 || Number(match[3]) > 2147483647) return null;
  return `https://t.me/${match[1].toLowerCase()}/${match[2]}${match[3] ? '?comment=' + match[3] : ''}`;
}

function monitorHandle(value) {
  if (typeof value !== 'string' || value !== value.trim()) return null;
  const handle = value.replace(/^@/, '');
  return MONITOR_HANDLE.test(handle) ? '@' + handle.toLowerCase() : null;
}

function monitorSource(value) {
  const source = value.trim();
  if (source.startsWith('@')) return monitorHandle(source);
  return source.includes('?') ? null : monitorPost(source);
}

function monitorLink(url, label) {
  const link = document.createElement('a');
  link.href = url;
  link.textContent = label;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  const app = webApp();
  if (app && typeof app.openTelegramLink === 'function') {
    link.addEventListener('click', (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      // The URL was built from an allowed public handle or message path.
      try {
        app.openTelegramLink(url);
        event.preventDefault();
      } catch { /* Use the validated anchor if the Telegram bridge is unavailable. */ }
    });
  }
  return link;
}

function monitorAction(text, handler, options = {}) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'monitor-button';
  button.textContent = text;
  if (options.source) button.setAttribute('aria-label', `${text}: ${options.source}`);
  if (options.write) button.dataset.monitorWrite = '';
  button.addEventListener('click', handler);
  return button;
}

function monitorText(tag, text, className = '') {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}

function showMonitorPanel(view, focus = false) {
  document.querySelectorAll('[data-monitor-view]').forEach((button) => {
    const selected = button.dataset.monitorView === view;
    if (selected) button.setAttribute('aria-current', 'true');
    else button.removeAttribute('aria-current');
    $(button.getAttribute('aria-controls')).hidden = !selected;
  });
  if (focus) $(`monitor-${view}-title`).focus();
}

function syncMonitorControls() {
  if (!monitor) return;
  const offline = navigator.onLine === false;
  const data = monitor.data;
  const full = data && data.sources.length >= data.source_limit;
  const ready = !offline && !monitor.loading && !monitor.stale && !!data;
  $('monitor-connection').textContent = offline
    ? 'Нет подключения. Показанные данные могут быть устаревшими.' : '';
  $('monitor-reload').disabled = offline || monitor.loading || monitorWriting;
  $('monitor-sources-reload').hidden = !monitor.stale || monitor.loading;
  $('monitor-sources-reload').disabled = offline || monitorWriting;
  $('monitor-add-button').disabled = !ready || Boolean(full) || monitorWriting;
  document.querySelectorAll('[data-monitor-write]').forEach((button) => {
    button.disabled = !ready || monitorWriting;
  });
  for (const view of ['search', 'recent']) {
    $(`monitor-${view}-button`).disabled = offline || !!monitor.lookups[view];
  }
  $('monitor-remove-confirm').disabled = !ready || monitorWriting;
}

function leaveMonitor() {
  monitor = null;
  if ($('monitor-remove-dialog').open) $('monitor-remove-dialog').close();
  for (const id of ['source-list', 'search-list', 'recent-list', 'state', 'pause', 'read-error',
    'delivery', 'last-poll', 'interval', 'capacity', 'remove-text', 'connection', 'change-note',
    'status-note', 'sources-note', 'add-note', 'search-note', 'recent-note']) {
    $('monitor-' + id).replaceChildren();
  }
  for (const view of ['add', 'search', 'recent']) $(`monitor-${view}-form`).reset();
  $('monitor-status-data').hidden = true;
  $('monitor-capacity').hidden = true;
}

function showMonitor() {
  monitor = { data: null, loading: false, stale: true, lookups: {}, removal: null };
  for (const view of ['search', 'recent']) $(`monitor-${view}-note`).textContent = MONITOR_LOOKUP_HINT[view];
  showMonitorPanel('status');
  showState('monitor');
  $('monitor-title').focus({ preventScroll: true });
  loadMonitor();
}

async function callMonitor(body) {
  const data = await call(MONITOR_PATH, body, undefined, MONITOR_TIMEOUT_MS);
  if (data?.ok !== true) throw new ApiError(200);
  return data;
}

function monitorFailure(error, session) {
  if (monitor !== session) return null;
  if (error instanceof ApiError && [401, 403].includes(error.status)) {
    monitorAllowed = false;
    const message = error.status === 401 ? errorText(error) : 'Доступ к монитору недоступен.';
    switchTab('profile');
    document.querySelector('[data-tab="profile"]').focus({ preventScroll: true });
    showToast(message);
    return null;
  }
  if (navigator.onLine === false) return 'Нет подключения к интернету.';
  if (error instanceof ApiError && error.detail) return error.detail;
  if (error instanceof ApiError && error.status === 429) return 'Слишком много запросов. Подождите и попробуйте снова.';
  return errorText(error);
}

function renderMonitorStatus(data) {
  $('monitor-state').textContent = data.state;
  $('monitor-pause').textContent = data.pause;
  $('monitor-pause-row').hidden = !data.pause;
  $('monitor-read-error').textContent = data.read_error;
  $('monitor-read-error-row').hidden = !data.read_error;
  $('monitor-delivery').textContent = data.delivery_state;
  const poll = data.last_poll;
  // The worker emits a UTC timestamp without an offset; accept ISO as well.
  const iso = typeof poll === 'string' && /^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d$/.test(poll)
    ? poll.replace(' ', 'T') + 'Z' : poll;
  const date = poll ? new Date(iso) : null;
  $('monitor-last-poll').textContent = date && Number.isFinite(date.getTime())
    ? date.toLocaleString('ru-RU', { timeZone: 'UTC' }) + ' UTC' : (poll || 'Ещё не было');
  $('monitor-interval').textContent = `${data.interval} с`;
  $('monitor-status-data').hidden = false;
}

function renderMonitorSources(data) {
  const list = $('monitor-source-list');
  const focused = list.contains(document.activeElement);
  list.replaceChildren();
  $('monitor-capacity').textContent = `${data.sources.length} / ${data.source_limit}`;
  $('monitor-capacity').setAttribute('aria-label', `Источников: ${data.sources.length} из ${data.source_limit}`);
  $('monitor-capacity').hidden = false;
  for (const source of data.sources) {
    const row = monitorText('li', '');
    row.append(monitorText('strong', source, 'monitor-mono'));
    const actions = monitorText('div', '', 'monitor-row-actions');
    actions.append(monitorAction('Совпадения', () => {
      $('monitor-recent-input').value = source;
      showMonitorPanel('recent', true);
      lookupMonitor('recent');
    }, { source }), monitorAction('Удалить', (event) => confirmMonitorRemoval(source, event.currentTarget), { source, write: true }));
    row.append(actions);
    list.append(row);
  }
  if (focused) $('monitor-sources-title').focus({ preventScroll: true });
}

async function loadMonitor() {
  const session = monitor;
  if (!session || session.loading) return;
  if (monitorWriting) {
    if (!session.data) $('monitor-status-note').textContent = 'Ждём завершения изменения источника…';
    syncMonitorControls();
    return;
  }
  if (navigator.onLine === false) {
    $('monitor-status-note').textContent = session.data ? 'Статус не обновлён.' : 'Статус пока недоступен.';
    $('monitor-sources-note').textContent = session.data ? 'Список не обновлён.' : 'Список пока недоступен.';
    syncMonitorControls();
    return;
  }
  session.loading = true;
  const statusNote = $('monitor-status-note');
  const sourcesNote = $('monitor-sources-note');
  statusNote.textContent = 'Загружаем статус…';
  sourcesNote.textContent = 'Загружаем источники…';
  syncMonitorControls();
  try {
    const data = await callMonitor();
    if (monitor !== session) return;
    if (!Array.isArray(data.sources) || !data.sources.every((source) => typeof source === 'string')
        || !Number.isInteger(data.source_limit) || !Number.isFinite(data.interval)) throw new ApiError(200);
    session.data = data;
    session.stale = false;
    renderMonitorStatus(data);
    renderMonitorSources(data);
    statusNote.textContent = '';
    sourcesNote.textContent = data.sources.length >= data.source_limit
      ? 'Достигнут лимит. Удалите источник, чтобы добавить другой.'
      : data.sources.length ? '' : 'Нет источников. Добавьте группу или публичный пост.';
  } catch (error) {
    const message = monitorFailure(error, session);
    if (!message) return;
    session.stale = true;
    statusNote.textContent = (session.data ? 'Статус не обновлён. ' : 'Не удалось загрузить статус. ') + message;
    sourcesNote.textContent = (session.data ? 'Список устарел. ' : 'Не удалось загрузить источники. ') + message;
  } finally {
    if (monitor === session) {
      session.loading = false;
      syncMonitorControls();
    }
  }
}

function resetMonitorLookup(view) {
  if (!monitor) return;
  delete monitor.lookups[view];
  $(`monitor-${view}-list`).replaceChildren();
  $(`monitor-${view}-note`).textContent = MONITOR_LOOKUP_HINT[view];
  syncMonitorControls();
}

async function lookupMonitor(view) {
  const session = monitor;
  if (!session) return;
  resetMonitorLookup(view);
  const input = $(`monitor-${view}-input`).value.trim();
  const source = view === 'recent' ? monitorSource(input) : null;
  const note = $(`monitor-${view}-note`);
  if (view === 'recent' ? !source : input.length < 2 || input.length > 100) {
    note.textContent = view === 'recent' ? MONITOR_SOURCE_HINT : 'Введите от 2 до 100 символов.';
    return;
  }
  if (navigator.onLine === false) {
    note.textContent = 'Нет подключения к интернету.';
    return;
  }
  const ticket = {};
  session.lookups[view] = ticket;
  const current = () => monitor === session && session.lookups[view] === ticket;
  note.textContent = view === 'search' ? 'Ищем публичные группы…' : `Проверяем ${source}…`;
  syncMonitorControls();
  try {
    const { items } = await callMonitor(view === 'search' ? { action: view, query: input } : { action: view, source });
    if (!current()) return;
    if (!Array.isArray(items)) throw new ApiError(200);
    const rows = items.map((item) => {
      const row = document.createElement('li');
      if (view === 'search') {
        const handle = monitorHandle(item?.handle);
        row.append(monitorText('strong', item?.title || handle || 'Группа без названия'));
        if (handle) {
          row.append(monitorLink(`https://t.me/${handle.slice(1)}`, handle));
          row.append(monitorAction('Выбрать для добавления', () => {
            $('monitor-add-input').value = handle;
            $('monitor-add-note').textContent = '';
            showMonitorPanel('sources');
            $('monitor-add-input').focus();
          }, { source: handle }));
        }
      } else {
        const link = monitorPost(item?.link);
        row.append(monitorText('p', item?.text || 'Сообщение без текста'));
        if (link) row.append(monitorLink(link, 'Открыть в Telegram'));
      }
      return row;
    });
    $(`monitor-${view}-list`).replaceChildren(...rows);
    note.textContent = rows.length ? (view === 'search' ? `Найдено групп: ${rows.length}` : `Совпадения для ${source}: ${rows.length}`)
      : view === 'search' ? 'Групп не найдено. Попробуйте другой запрос.' : `Для ${source} совпадений нет.`;
  } catch (error) {
    if (!current()) return;
    const message = monitorFailure(error, session);
    if (message) note.textContent = message;
  } finally {
    if (current()) {
      delete session.lookups[view];
      syncMonitorControls();
    }
  }
}

function confirmMonitorRemoval(source, trigger) {
  if (!monitor || trigger.disabled) return;
  monitor.removal = { source, trigger };
  $('monitor-remove-text').textContent = `Монитор перестанет проверять ${source}.`;
  $('monitor-remove-dialog').showModal();
}

async function changeMonitorSource(action, value) {
  const session = monitor;
  if (!session || monitorWriting || session.loading || session.stale || navigator.onLine === false) return;
  const source = monitorSource(value);
  const note = action === 'add' ? $('monitor-add-note') : $('monitor-change-note');
  if (!source) {
    note.textContent = MONITOR_SOURCE_HINT;
    return;
  }
  if (action === 'add' && $('monitor-add-button').disabled) return;
  monitorWriting = true;
  $('monitor-change-note').textContent = '';
  note.textContent = action === 'add' ? 'Добавляем источник…' : 'Удаляем источник…';
  syncMonitorControls();
  try {
    const data = await callMonitor({ action, source });
    if (monitor !== session) return;
    note.textContent = data.message || 'Запрос обработан. Проверьте список источников.';
    if (action === 'add' && data.outcome === 'added' && monitorSource($('monitor-add-input').value) === source) {
      $('monitor-add-input').value = '';
    }
  } catch (error) {
    const message = monitorFailure(error, session);
    if (message) note.textContent = `Не удалось подтвердить изменение. ${message} Проверьте список перед повтором.`;
  } finally {
    monitorWriting = false;
    // A write may have reached the server even if the request timed out or the admin left.
    if (monitor) {
      monitor.stale = true;
      loadMonitor();
    }
  }
}

function initMonitor() {
  $('open-monitor').addEventListener('click', () => switchTab('monitor'));
  $('monitor-back').addEventListener('click', () => switchTab('profile'));
  $('monitor-reload').addEventListener('click', loadMonitor);
  $('monitor-sources-reload').addEventListener('click', loadMonitor);
  document.querySelectorAll('[data-monitor-view]').forEach((button) => {
    button.addEventListener('click', () => showMonitorPanel(button.dataset.monitorView, true));
  });
  for (const view of ['search', 'recent']) {
    $(`monitor-${view}-input`).addEventListener('input', () => resetMonitorLookup(view));
    $(`monitor-${view}-form`).addEventListener('submit', (event) => {
      event.preventDefault();
      if (!$(`monitor-${view}-button`).disabled) lookupMonitor(view);
    });
  }
  $('monitor-add-form').addEventListener('submit', (event) => {
    event.preventDefault();
    changeMonitorSource('add', $('monitor-add-input').value);
  });
  $('monitor-remove-dialog').addEventListener('submit', (event) => {
    event.preventDefault();
    const removal = monitor?.removal;
    if (!removal) return;
    monitor.removal = null;
    $('monitor-remove-dialog').close();
    if (event.submitter === $('monitor-remove-confirm')) {
      $('monitor-sources-title').focus({ preventScroll: true });
      changeMonitorSource('remove', removal.source);
    } else removal.trigger.focus({ preventScroll: true });
  });
  $('monitor-remove-dialog').addEventListener('cancel', () => {
    if (monitor) monitor.removal = null;
  });
  window.addEventListener('offline', syncMonitorControls);
  window.addEventListener('online', () => {
    syncMonitorControls();
    if (!monitorWriting) loadMonitor();
  });
}

function switchTab(name) {
  if (name === 'monitor' && (!monitorAllowed || tab !== 'profile')) return;
  if (name === 'analytics' && !premium) {
    openPremiumModal();
    return;
  }
  if (name === tab) return;
  const fromMonitor = tab === 'monitor';
  if (fromMonitor) leaveMonitor();
  haptic();
  ++requestSeq;
  $('feed-list').removeAttribute('aria-busy');
  window.scrollTo(0, 0);
  tab = name;
  syncUndo();
  syncTabs();
  if (name === 'profile') {
    showProfile();
    if (fromMonitor && monitorAllowed) $('open-monitor').focus();
    return;
  }
  if (name === 'monitor') {
    showMonitor();
    return;
  }
  if (name === 'analytics') {
    showAnalytics();
    return;
  }
  if (name === 'freelance') {
    showFreelance();
    return;
  }
  showState('loading');
  loadList();
}

function resetFilters(opts) {
  filters.spheres.clear();
  filters.remote = null;
  filters.minSalary = null;
  filters.location = null;
  filters.stopWords = null;
  if (options) syncFilterBar();
  if (!(opts && opts.silent)) loadList();
}

async function loadList() {
  const listTab = tab;
  const seq = ++requestSeq;
  const isCurrent = () => seq === requestSeq && listTab === tab;
  $('feed-list').setAttribute('aria-busy', 'true');
  try {
    const data = await call(loadPath(listTab));
    if (!isCurrent()) return;
    if (listTab === 'feed' && !options) {
      options = data.options || {};
      buildFilterBar();
      syncTabs();
    }
    if (listTab === 'feed') renderPremium(data.premium);
    if (listTab === 'applications') renderApplications(data.items);
    else renderList(data.items, listTab);
  } catch (error) {
    if (isCurrent()) showError(errorText(error));
  } finally {
    if (isCurrent()) $('feed-list').removeAttribute('aria-busy');
  }
}

const OB_LOCATIONS = [
  { key: 'omsk', label: '🏢 Только Омск' },
  { key: 'remote', label: '🏠 Удалёнка' },
  { key: 'all', label: '🌐 Омск и удалёнка' }
];
const OB_SALARIES = [30000, 50000, 80000];
const OB_FLAGS = [
  { key: 'construction', label: '🏗️ Стройка' },
  { key: 'cold', label: '📞 Холодные звонки' },
  { key: 'debt', label: '💸 Взыскание долгов' }
];
const OB_FADE_MS = 240;
const ob = { step: 0, location: 'all', spheres: new Set(), salary: OB_SALARIES[0], flags: new Set(), busy: false };

function locationKeyOf(saved) {
  if (saved.remote && saved.city) return 'all';
  return saved.remote ? 'remote' : 'omsk';
}

function firstName() {
  const app = webApp();
  const user = app && app.initDataUnsafe ? app.initDataUnsafe.user : null;
  return user && user.first_name ? user.first_name : '';
}

function knownKeys(list) {
  return new Set(((onboardingOptions && onboardingOptions[list]) || []).map((item) => item.key));
}

function setObOption(button, on) {
  button.classList.toggle('is-on', on);
  const attr = button.getAttribute('role') === 'radio' ? 'aria-checked' : 'aria-pressed';
  button.setAttribute(attr, String(on));
}

function obOption(label, index, role, onClick) {
  const button = $('ob-option-template').content.firstElementChild.cloneNode(true);
  button.querySelector('[data-label]').textContent = label;
  button.style.setProperty('--i', String(index));
  if (role) button.setAttribute('role', role);
  button.addEventListener('click', () => {
    haptic();
    onClick(button);
  });
  return button;
}

function toggleSetOption(set, key) {
  return (button) => {
    if (!set.delete(key)) set.add(key);
    setObOption(button, set.has(key));
  };
}

function renderObOptions() {
  const locationButtons = OB_LOCATIONS.map((item, i) => {
    const button = obOption(item.label, i, 'radio', () => {
      ob.location = item.key;
      locationButtons.forEach((other, j) => setObOption(other, OB_LOCATIONS[j].key === item.key));
    });
    setObOption(button, item.key === ob.location);
    return button;
  });
  $('ob-location').replaceChildren(...locationButtons);

  const spheres = (onboardingOptions && onboardingOptions.spheres) || [];
  $('ob-spheres').replaceChildren(...spheres.map((item, i) => {
    const [, prefix = '', label] = /^(?:(\p{Extended_Pictographic}️?)\s+)?(.+)$/u.exec(item.label) || [];
    const button = obOption(label || item.label, i, null, toggleSetOption(ob.spheres, item.key));
    const icon = button.querySelector('[data-sphere-icon]');
    icon.textContent = prefix;
    icon.hidden = !icon.textContent;
    setObOption(button, ob.spheres.has(item.key));
    return button;
  }));

  const salaries = [...new Set([...OB_SALARIES, ob.salary])].sort((a, b) => a - b);
  const salaryButtons = salaries.map((value, i) => {
    const label = value === 0 ? 'Без минимума' : `от ${value.toLocaleString('ru-RU')} ₽`;
    const button = obOption(label, i, 'radio', () => {
      ob.salary = value;
      salaryButtons.forEach((other, j) => setObOption(other, salaries[j] === value));
    });
    setObOption(button, value === ob.salary);
    return button;
  });
  $('ob-salary').replaceChildren(...salaryButtons);

  const groups = knownKeys('stop_groups');
  $('ob-flags').replaceChildren(...OB_FLAGS.filter((item) => groups.has(item.key)).map((item, i) => {
    const button = obOption(item.label, i, null, toggleSetOption(ob.flags, item.key));
    setObOption(button, ob.flags.has(item.key));
    return button;
  }));
}

function goToStep(step) {
  ob.step = step;
  document.querySelectorAll('#onboarding [data-step]').forEach((section) => {
    const index = Number(section.dataset.step);
    section.classList.toggle('is-active', index === step);
    section.classList.toggle('is-past', index < step);
    section.inert = index !== step;
  });
  document.querySelectorAll('#onboarding [data-dot]').forEach((dot, i) => {
    dot.classList.toggle('is-done', i <= step);
  });
  const back = $('ob-back');
  const canGoBack = step > 0 && !ob.busy;
  back.style.opacity = canGoBack ? '1' : '0';
  back.disabled = !canGoBack;
}

function openOnboarding() {
  const saved = profile && profile.registered ? profile : null;
  ob.location = saved ? locationKeyOf(saved) : 'all';
  ob.spheres = new Set(saved ? saved.job_types : []);
  ob.flags = new Set(saved ? saved.stop_groups || [] : []);
  ob.salary = saved?.min_salary ?? OB_SALARIES[0];
  ob.busy = false;
  $('ob-save').disabled = false;
  $('ob-error').hidden = true;
  const name = firstName();
  $('ob-hello').textContent = name ? `Привет, ${name}!` : 'Привет!';
  renderObOptions();

  const overlay = $('onboarding');
  overlay.hidden = false;
  goToStep(0);
  $('app-shell').inert = true;
  document.body.style.overflow = 'hidden';
  // Два кадра: браузер должен отрисовать стартовое состояние, иначе transition не сработает.
  requestAnimationFrame(() => requestAnimationFrame(() => overlay.classList.add('is-visible')));
}

function closeOnboarding() {
  const overlay = $('onboarding');
  overlay.classList.remove('is-visible');
  overlay.inert = true;
  const finish = () => {
    overlay.hidden = true;
    overlay.inert = false;
    $('app-shell').inert = false;
    document.body.style.overflow = '';
    document.querySelector('[data-tab="feed"]').focus({ preventScroll: true });
    window.scrollTo(0, 0);
  };
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) finish();
  else setTimeout(finish, OB_FADE_MS);
}

async function saveOnboarding() {
  if (ob.busy) return;
  ob.busy = true;
  $('ob-back').disabled = true;
  $('ob-save').disabled = true;
  $('ob-error').hidden = true;
  haptic();
  try {
    const data = await call('/api/settings', {
      location: ob.location,
      spheres: [...ob.spheres],
      min_salary: ob.salary,
      stop_groups: [...ob.flags]
    });
    profile = data.profile;
    renderPremium(profile.is_premium);
  } catch (error) {
    $('ob-error').textContent = errorText(error);
    $('ob-error').hidden = false;
    $('ob-save').disabled = false;
    ob.busy = false;
    $('ob-back').disabled = false;
    return;
  }
  const app = webApp();
  if (app && app.HapticFeedback) app.HapticFeedback.notificationOccurred('success');
  resetFilters({ silent: true });
  tab = 'feed';
  syncTabs();
  showState('loading');
  loadList();
  closeOnboarding();
}

const SAVED_NAME_LIMIT = 60;
let savedSearches = [];

function savedFilterSpheres(list) {
  return (list || []).filter((key) => (options?.spheres || []).some((item) => item.key === key));
}

function renderSavedSearches(items) {
  const list = $('saved-list');
  list.replaceChildren();
  items.forEach((item) => {
    const row = document.createElement('li');
    row.className = 'flex items-center gap-2';
    const name = document.createElement('span');
    name.className = 'min-w-0 flex-1 truncate text-[15px] font-semibold';
    name.textContent = item.name;
    const show = document.createElement('button');
    show.type = 'button';
    show.className = 'shrink-0 rounded-xl bg-slate-900 px-3 py-2 text-xs font-bold text-white dark:bg-white dark:text-ink';
    show.textContent = 'Показать';
    show.addEventListener('click', () => applySavedSearch(item));
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'shrink-0 rounded-xl px-3 py-2 text-xs font-bold text-rose-600 dark:text-rose-400';
    remove.textContent = 'Удалить';
    remove.addEventListener('click', () => removeSavedSearch(item));
    row.append(name, show, remove);
    list.append(row);
  });
  list.hidden = items.length === 0;
  $('saved-empty').hidden = items.length > 0;
}

async function loadSavedSearches() {
  try {
    const data = await call('/api/saved_searches');
    savedSearches = data.items;
    renderSavedSearches(savedSearches);
  } catch (error) {
    savedSearches = [];
    renderSavedSearches([]);
  }
}

function applySavedSearch(item) {
  const f = item.filters;
  filters.spheres = new Set(savedFilterSpheres(f.spheres));
  filters.remote = null;
  filters.minSalary = f.min_salary ?? null;
  filters.location = f.location || null;
  filters.stopWords = f.stop_words?.length ? [...f.stop_words] : null;
  if (options) syncFilterBar();
  haptic();
  switchTab('feed');
  if (tab === 'feed') loadList();
}

async function removeSavedSearch(item) {
  if (!window.confirm(`Удалить подборку «${item.name}»?`)) return;
  try {
    await call(`/api/saved_searches/${item.id}`, undefined, 'DELETE');
    await loadSavedSearches();
    showToast('Подборка удалена');
  } catch (error) {
    $('saved-error').textContent = errorText(error);
    $('saved-error').hidden = false;
  }
}

async function saveCurrentSearch() {
  const error = $('saved-error');
  error.hidden = true;
  const name = (window.prompt('Как назвать подборку? Например: «Удалёнка IT»', '') || '').trim();
  if (!name) return;
  if (name.length > SAVED_NAME_LIMIT) {
    error.textContent = `Название не длиннее ${SAVED_NAME_LIMIT} символов.`;
    error.hidden = false;
    return;
  }
  const body = {
    name,
    filters_json: {
      location: !profile?.city ? 'remote' : profile.remote ? 'all' : 'omsk',
      spheres: [...(profile?.job_types || [])],
      stop_words: [...(profile?.stop_words || [])],
      min_salary: profile?.min_salary ?? null,
    },
  };
  try {
    await call('/api/saved_searches', body, 'POST');
    await loadSavedSearches();
    haptic();
    showToast('Подборка сохранена');
  } catch (failure) {
    error.textContent = failure instanceof ApiError && failure.status === 409
      ? 'Лимит подборок. Удали одну из списка.'
      : errorText(failure);
    error.hidden = false;
  }
}

function renderSettingsSummary() {
  if (!profile || !profile.registered) {
    $('settings-summary').textContent = 'Настройки еще не заданы.';
    return;
  }
  const labelOf = (list, key) => {
    const found = ((onboardingOptions && onboardingOptions[list]) || []).find((item) => item.key === key);
    return found ? found.label : key;
  };
  const spheres = profile.job_types.map((key) => labelOf('spheres', key)).join(', ') || 'все';
  const flags = (profile.stop_groups || []).map((key) => labelOf('stop_groups', key)).join(', ') || 'ничего';
  const salary = Number(profile.min_salary).toLocaleString('ru-RU');
  $('settings-summary').textContent = `Сферы: ${spheres}. Зарплата от ${salary} ₽. Скрываю: ${flags}.`;
}

const DEMO_PROMPTS = {
  filter: {
    title: 'Чтобы фильтровать вакансии, перейди в бота 👇',
    text: 'В боте фильтры по сферам, зарплате и удалёнке работают сразу и сохраняются.',
  },
  nav: {
    title: 'Этот раздел открывается в боте 👇',
    text: 'Лента, сохранённые поиски, аналитика и профиль доступны после входа через бота.',
  },
  card: {
    title: 'Хочешь увидеть описание и откликнуться? Открывай бота!',
    text: 'В боте полное описание, контакты работодателя и кнопка отклика.',
  },
};

const DEMO_FALLBACK = [
  { title: 'Frontend разработчик', company: 'Digital-студия, Омск', salary: { from: 80000, to: 120000, currency: 'RUB' }, description: 'Разработка интерфейсов на React, работа с дизайнерами и API. Удалённый формат, гибкий график.' },
  { title: 'Оператор поддержки', company: 'Телеком-провайдер', salary: { from: 40000, to: 55000, currency: 'RUB' }, description: 'Ответы клиентам в чате и по телефону, работа с базой знаний. Обучение и наставник.' },
  { title: 'Продавец-консультант', company: 'Торговая сеть, Омск', salary: { from: 45000, to: 60000, currency: 'RUB' }, description: 'Консультации покупателей, выкладка товара, работа с кассой. Опыт не нужен.' },
  { title: 'Менеджер по продажам', company: 'Строительная компания', salary: { from: 60000, to: 90000, currency: 'RUB' }, description: 'Работа с входящими заявками, ведение клиентской базы, выездные встречи.' },
  { title: 'Бухгалтер-помощник', company: 'Логистическая компания', salary: { from: 55000, to: null, currency: 'RUB' }, description: 'Ведение первички, сверки с контрагентами, помощь главному бухгалтеру.' },
  { title: 'Курьер на личном авто', company: 'Доставка продуктов', salary: { from: 70000, to: null, currency: 'RUB' }, description: 'Доставка заказов по Омску, гибкий график, выплаты каждую неделю.' },
  { title: 'Оператор call-центра', company: 'Удалённая работа', salary: { from: 35000, to: 45000, currency: 'RUB' }, description: 'Приём звонков по скриптам, работа из дома, график 2/2 или 5/2.' },
  { title: 'SMM-специалист', company: 'Маркетинговое агентство', salary: { from: 50000, to: 75000, currency: 'RUB' }, description: 'Ведение соцсетей клиентов, готовые контент-планы, удалённый формат.' },
];

function openDemoModal(kind) {
  const prompt = DEMO_PROMPTS[kind] || DEMO_PROMPTS.card;
  $('demo-modal-title').textContent = prompt.title;
  $('demo-modal-text').textContent = prompt.text;
  $('demo-modal').hidden = false;
  $('demo-modal').querySelector('a').focus();
}

function closeDemoModal() {
  $('demo-modal').hidden = true;
}

function demoCard(item) {
  const card = document.createElement('button');
  card.type = 'button';
  card.className = 'group flex w-full flex-col rounded-3xl border border-slate-200 bg-white p-5 text-left shadow-sm transition hover:-translate-y-0.5 hover:shadow-lg active:scale-[0.99] dark:border-white/5 dark:bg-zinc-900';
  card.addEventListener('click', () => openDemoModal('card'));
  const top = document.createElement('div');
  top.className = 'flex items-start justify-between gap-3';
  const title = document.createElement('h3');
  title.className = 'text-lg font-bold leading-snug tracking-tight';
  title.textContent = item.title;
  const salary = document.createElement('p');
  salary.className = 'shrink-0 rounded-full bg-accent/10 px-3 py-1 text-sm font-bold text-accent';
  salary.textContent = demoSalaryText(item.salary);
  top.append(title, salary);
  const company = document.createElement('p');
  company.className = 'mt-2 text-sm text-slate-500 dark:text-zinc-400';
  company.textContent = item.company || '';
  const description = document.createElement('p');
  description.className = 'mt-4 line-clamp-3 select-none text-[15px] leading-relaxed text-slate-600 blur-[3px] dark:text-zinc-400';
  description.textContent = item.description || '';
  const more = document.createElement('p');
  more.className = 'mt-4 text-sm font-semibold text-slate-900 group-hover:text-accent dark:text-white';
  more.textContent = 'Открыть описание в боте →';
  card.append(top, company, description, more);
  return card;
}

function demoSalaryText(salary) {
  if (!salary || (!salary.from && !salary.to)) return 'Зарплата не указана';
  if (salary.from && salary.to) return `${salary.from.toLocaleString('ru-RU')} – ${salary.to.toLocaleString('ru-RU')} ₽`;
  return `от ${(salary.from || salary.to).toLocaleString('ru-RU')} ₽`;
}

function setDemoLayout(on) {
  $('app-shell').classList.toggle('max-w-xl', !on);
  $('app-shell').classList.toggle('max-w-6xl', on);
  $('demo-dock').hidden = !on;
}

async function startDemo() {
  showState('demo');
  setDemoLayout(true);
  const list = $('demo-list');
  list.replaceChildren();
  $('demo-error').hidden = true;
  let items = DEMO_FALLBACK;
  try {
    const response = await fetch(API_BASE + '/api/demo_vacancies', { cache: 'no-store', signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) });
    if (!response.ok) throw new ApiError(response.status);
    const body = await response.json();
    if (body.items && body.items.length) items = body.items;
  } catch (error) {
    items = DEMO_FALLBACK;
  }
  list.replaceChildren(...items.slice(0, 8).map(demoCard));
}

async function start() {
  showState('loading');
  const app = webApp();
  initData = app && app.initData ? app.initData : '';
  if (!initData) {
    await startDemo();
    return;
  }
  try {
    const auth = await call('/api/auth', { initData });
    profile = auth.profile || null;
    monitorAllowed = profile?.can_manage_monitor === true;
    onboardingOptions = auth.options || null;
    renderPremium(profile && profile.is_premium);
    if (profile?.registered) loadCandidate();
  } catch (error) {
    showError(errorText(error));
    return;
  }
  if (!onboardingShown) {
    onboardingShown = true;
    openOnboarding();
    return;
  }
  await loadList();
}

document.addEventListener('DOMContentLoaded', () => {
  const app = webApp();
  if (app) {
    app.ready();
    app.expand();
    if (typeof app.onEvent === 'function') app.onEvent('themeChanged', onSystemThemeChange);
  }
  initMonitor();
  function refreshView() {
    if (!onboardingShown) return start();
    if (tab === 'profile') return showProfile();
    if (tab === 'analytics') return showAnalytics();
    if (tab === 'monitor') return loadMonitor();
    showState('loading');
    return loadList();
  }
  $('refresh').addEventListener('click', refreshView);
  $('retry').addEventListener('click', refreshView);
  $('open-analytics').addEventListener('click', () => switchTab('analytics'));
  $('freelance-cats-done').addEventListener('click', async () => {
    if (!FREELANCE_STORE.chosen.size) {
      haptic();
      $('freelance-cats-done').textContent = 'Выбери хотя бы одну тему';
      window.setTimeout(() => { $('freelance-cats-done').textContent = 'Показать заказы'; }, 1800);
      return;
    }
    haptic();
    await call('/api/freelance', { categories: [...FREELANCE_STORE.chosen] }, 'POST').catch(() => {});
    FREELANCE_STORE.onboarded = true;
    loadFreelance();
  });
  $('freelance-edit-cats').addEventListener('click', () => {
    $('freelance-welcome').hidden = false;
    $('freelance-toolbar').hidden = true;
    renderFreelanceCats();
  });
  $('analytics-search').addEventListener('input', onKeywordInput);
  $('analytics-back').addEventListener('click', () => {
    switchTab('profile');
    $('open-analytics').focus({ preventScroll: true });
  });
  document.querySelectorAll('#onboarding [data-next]').forEach((button) => {
    button.addEventListener('click', () => {
      haptic();
      goToStep(ob.step + 1);
    });
  });
  $('ob-back').addEventListener('click', () => {
    if (ob.step > 0) goToStep(ob.step - 1);
  });
  $('ob-save').addEventListener('click', saveOnboarding);
  $('edit-settings').addEventListener('click', () => {
    haptic();
    openOnboarding();
  });
  $('open-bot').addEventListener('click', openBot);
  document.querySelectorAll('[data-demo-prompt]').forEach((element) => {
    element.addEventListener('click', () => openDemoModal(element.dataset.demoPrompt));
  });
  $('demo-modal-close').addEventListener('click', closeDemoModal);
  $('demo-modal').addEventListener('click', (event) => {
    if (event.target === event.currentTarget) closeDemoModal();
  });
  $('reset-filters').addEventListener('click', () => resetFilters());
  document.querySelectorAll('[data-tab]').forEach((button) => {
    button.addEventListener('click', () => switchTab(button.dataset.tab));
  });
  document.querySelectorAll('[data-goto-profile]').forEach((button) => {
    button.addEventListener('click', () => switchTab('profile'));
  });
  $('premium-buy').addEventListener('click', buyPremium);
  $('profile-form').addEventListener('submit', saveCandidate);
  $('profile-improve').addEventListener('click', improveCandidate);
  $('profile-improve-undo').addEventListener('click', undoImprove);
  $('undo-skip').addEventListener('click', undoSkip);
  $('undo-skip-wrap').hidden = true;
  $('saved-save').addEventListener('click', saveCurrentSearch);
  $('profile-modal-go').addEventListener('click', goToProfileFromModal);
  $('profile-modal-close').addEventListener('click', closeProfileModal);
  $('profile-modal').addEventListener('click', (event) => {
    if (event.target === event.currentTarget) closeProfileModal();
  });
  $('referral-share').addEventListener('click', shareReferral);
  document.querySelectorAll('.theme-option').forEach((button) => {
    button.addEventListener('click', () => setTheme(button.dataset.theme));
  });
  $('modal-close').addEventListener('click', closePremiumModal);
  $('modal-pay').addEventListener('click', buyPremium);
  $('premium-modal').addEventListener('click', (event) => {
    if (event.target === event.currentTarget) closePremiumModal();
  });
  if (typeof window.matchMedia === 'function') {
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', onSystemThemeChange);
  }
  document.addEventListener('keydown', (event) => {
    if (!$('profile-modal').hidden && event.key === 'Escape') closeProfileModal();
    if ($('premium-modal').hidden) return;
    if (event.key === 'Escape') closePremiumModal();
    if (event.key === 'Tab') {
      event.preventDefault();
      (document.activeElement === $('modal-pay') ? $('modal-close') : $('modal-pay')).focus();
    }
  });
  start();
});
