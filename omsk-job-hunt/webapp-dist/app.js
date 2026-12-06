'use strict';

const API_BASE = 'https://omwork-moralcode.msk1.amvera.tech';
const REQUEST_TIMEOUT_MS = 15000;
const LETTER_TIMEOUT_MS = 40000;
const STATES = ['loading', 'error', 'feed', 'profile', 'analytics', 'no-bot'];
const BOT_LINK = 'https://t.me/omwork_bot';
const PREMIUM_PRICE = 'Купить за 100 ₽';
const PAYMENT_ERROR = 'Не удалось открыть оплату. Попробуй ещё раз.';
const TOAST_MS = 2200;
const salaryLabel = (value) => `от ${value / 1000} тыс`;
const EMPTY_DESCRIPTION = 'Описание скрыто работодателем. Нажмите, чтобы открыть на hh.ru';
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
let premium = false;
let toastTimer = 0;
let profile = null;
let onboardingOptions = null;
let onboardingShown = false;
const filters = { spheres: new Set(), remote: null, minSalary: null };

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
  if (error instanceof ApiError) return SERVER_ERROR;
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
    throw new NetworkError();
  }
  if (!response.ok) throw new ApiError(response.status);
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

function setFavoriteUi(button, on) {
  button.classList.toggle('is-on', on);
  button.setAttribute('aria-pressed', String(on));
  button.setAttribute('aria-label', on ? 'Убрать из избранного' : 'В избранное');
}

async function toggleFavorite(item, card, button) {
  const next = !item.is_favorite;
  item.is_favorite = next;
  setFavoriteUi(button, next);
  const path = '/api/favorites/' + encodeURIComponent(item.key);
  try {
    await call(path, null, next ? 'POST' : 'DELETE');
  } catch (error) {
    item.is_favorite = !next;
    setFavoriteUi(button, !next);
    $('count').textContent = FAVORITE_ERROR;
    return;
  }
  haptic();
  if (!next && tab === 'favorites') {
    card.remove();
    syncListState();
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

  const favorite = card.querySelector('[data-favorite]');
  setFavoriteUi(favorite, Boolean(item.is_favorite));
  favorite.addEventListener('click', () => toggleFavorite(item, card, favorite));

  card.querySelectorAll('[data-lock]').forEach((icon) => {
    icon.hidden = premium;
  });
  bindLetter(item, card, body);
  const summaryButton = card.querySelector('[data-summary]');
  summaryButton.hidden = !description;
  summaryButton.addEventListener('click', () => onSummaryClick(item, card));

  return card;
}

function syncListState() {
  const count = $('feed-list').children.length;
  $('feed-empty').hidden = count > 0;
  $('count').textContent = count
    ? `${count} ${plural(count, 'вакансия', 'вакансии', 'вакансий')}`
    : '';
}

function renderList(items, favoritesTab) {
  const template = $('card-template');
  $('feed-list').replaceChildren(...items.map((item) => buildCard(template, item)));
  $('feed-empty-title').textContent = favoritesTab ? 'В избранном пока пусто' : 'Ничего не нашлось';
  $('feed-empty-text').textContent = favoritesTab
    ? 'Нажми сердечко на вакансии в ленте, и она появится здесь.'
    : 'Сними часть фильтров или поменяй настройки в боте.';
  $('reset-filters').hidden = favoritesTab;
  syncListState();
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

function syncTabs() {
  document.querySelectorAll('[data-tab]').forEach((button) => {
    const on = button.dataset.tab === (tab === 'analytics' ? 'profile' : tab);
    button.classList.toggle('is-active', on);
    if (on) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  $('tabs').hidden = !onboardingShown;
  $('filters').hidden = !options || tab !== 'feed';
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
  $('premium-banner').hidden = premium;
  $('analytics-premium').hidden = premium;
  document.querySelectorAll('[data-lock]').forEach((icon) => {
    icon.hidden = premium;
  });
}

function showProfile() {
  renderPremium(premium);
  renderSettingsSummary();
  showState('profile');
  loadReferrals();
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

async function showAnalytics() {
  const seq = ++requestSeq;
  showState('analytics');
  salaryData = null;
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

function switchTab(name) {
  if (name === 'analytics' && !premium) {
    openPremiumModal();
    return;
  }
  if (name === tab) return;
  haptic();
  ++requestSeq;
  $('feed-list').removeAttribute('aria-busy');
  window.scrollTo(0, 0);
  tab = name;
  syncTabs();
  if (name === 'profile') {
    showProfile();
    return;
  }
  if (name === 'analytics') {
    showAnalytics();
    return;
  }
  showState('loading');
  loadList();
}

function resetFilters(opts) {
  filters.spheres.clear();
  filters.remote = null;
  filters.minSalary = null;
  if (options) syncFilterBar();
  if (!(opts && opts.silent)) loadList();
}

async function loadList() {
  const favoritesTab = tab === 'favorites';
  const seq = ++requestSeq;
  $('feed-list').setAttribute('aria-busy', 'true');
  try {
    const data = await call(favoritesTab ? '/api/favorites' : feedPath());
    if (seq !== requestSeq) return;
    if (!favoritesTab && !options) {
      options = data.options || {};
      buildFilterBar();
      syncTabs();
    }
    if (!favoritesTab) {
      renderPremium(data.premium);
    }
    renderList(data.items, favoritesTab);
  } catch (error) {
    if (seq !== requestSeq) return;
    showError(errorText(error));
  } finally {
    if (seq === requestSeq) $('feed-list').removeAttribute('aria-busy');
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

async function start() {
  showState('loading');
  const app = webApp();
  initData = app && app.initData ? app.initData : '';
  if (!initData) {
    showState('no-bot');
    return;
  }
  try {
    const auth = await call('/api/auth', { initData });
    profile = auth.profile || null;
    onboardingOptions = auth.options || null;
    renderPremium(profile && profile.is_premium);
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
  function refreshView() {
    if (!onboardingShown) return start();
    if (tab === 'profile') return showProfile();
    if (tab === 'analytics') return showAnalytics();
    showState('loading');
    return loadList();
  }
  $('refresh').addEventListener('click', refreshView);
  $('retry').addEventListener('click', refreshView);
  $('open-analytics').addEventListener('click', () => switchTab('analytics'));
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
  $('reset-filters').addEventListener('click', () => resetFilters());
  document.querySelectorAll('[data-tab]').forEach((button) => {
    button.addEventListener('click', () => switchTab(button.dataset.tab));
  });
  document.querySelectorAll('[data-goto-profile]').forEach((button) => {
    button.addEventListener('click', () => switchTab('profile'));
  });
  $('premium-buy').addEventListener('click', buyPremium);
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
    if ($('premium-modal').hidden) return;
    if (event.key === 'Escape') closePremiumModal();
    if (event.key === 'Tab') {
      event.preventDefault();
      (document.activeElement === $('modal-pay') ? $('modal-close') : $('modal-pay')).focus();
    }
  });
  start();
});
