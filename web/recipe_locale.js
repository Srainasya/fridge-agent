"use strict";

// Translate public recipe text only. Original API records, quantities and URLs
// stay intact. Household conversations and stock never enter this module.
var RecipeLocale = (() => {
  const STORE = "fridge-recipe-zh-v1";
  const DAY_STORE = "fridge-recipe-translation-budget-v1";
  const LIMIT = 384;
  const AGE = 30 * 86400000;
  const chinese = text => /[\u3400-\u9fff]/.test(text);
  const key = text => text.trim().toLowerCase().replace(/\s+/g, " ");
  let dictionaryPromise;
  let nativePromise;
  const inflight = new Map();
  let remoteFailureUntil = 0;

  async function dictionary() {
    if (!dictionaryPromise) dictionaryPromise = fetch('/recipe-zh.json').then(response => {
      if (!response.ok) throw new Error('Dictionary unavailable');
      return response.json();
    }).then(data => ({titles:data.titles || {}, ingredients:data.ingredients || {}, units:data.units || {}}))
      .catch(() => ({titles:{}, ingredients:{}, units:{}}));
    return dictionaryPromise;
  }

  function prepare() {
    if (!nativePromise && typeof Translator !== 'undefined') {
      nativePromise = (async () => {
        const options = {sourceLanguage:'en', targetLanguage:'zh-Hant'};
        if (await Translator.availability(options) !== 'available') return null;
        return Translator.create(options);
      })().catch(() => null);
    }
  }

  function entries() {
    try {
      const raw = localStorage.getItem(STORE);
      if (!raw || raw.length > 1500000) return [];
      const data = JSON.parse(raw);
      if (!Array.isArray(data)) return [];
      return data.filter(row => row && typeof row.text === 'string' && typeof row.zh === 'string'
        && chinese(row.zh) && Number.isFinite(row.at) && row.at <= Date.now() + 300000
        && Date.now() - row.at <= AGE).slice(0, LIMIT);
    } catch (_) { return []; }
  }

  function cached(text) { return entries().find(row => row.text === text)?.zh || ''; }

  function remember(text, zh) {
    if (!zh || !chinese(zh)) return;
    const saved = [{text, zh, at:Date.now()}, ...entries().filter(row => row.text !== text)].slice(0, LIMIT);
    try { localStorage.setItem(STORE, JSON.stringify(saved)); } catch (_) { /* Optional cache. */ }
  }

  function reserve(characters) {
    const day = new Date().toISOString().slice(0, 10);
    let used = 0;
    try {
      const old = JSON.parse(localStorage.getItem(DAY_STORE) || '{}');
      if (old.day === day && Number.isFinite(old.used)) used = Math.max(0, old.used);
    } catch (_) { /* No saved usage. */ }
    if (used + characters > 4500) return false;
    try { localStorage.setItem(DAY_STORE, JSON.stringify({day, used:used + characters})); } catch (_) { /* Provider still enforces its own limit. */ }
    return true;
  }

  function decode(text) {
    const entities = {amp:'&', lt:'<', gt:'>', quot:'"', apos:"'", nbsp:' '};
    return text.replace(/&(#x[0-9a-f]+|#\d+|amp|lt|gt|quot|apos|nbsp);/gi, (whole, name) => {
      if (name[0] !== '#') return entities[name.toLowerCase()] || whole;
      const point = name[1].toLowerCase() === 'x' ? parseInt(name.slice(2),16) : Number(name.slice(1));
      return point >= 0 && point <= 0x10ffff ? String.fromCodePoint(point) : whole;
    });
  }

  function faithfulNumbers(source, translated) {
    const numbers = text => text.normalize('NFKC').replaceAll('⁄', '/').match(/\d+(?:[.,/]\d+)*/g) || [];
    const expected = numbers(source), actual = numbers(translated);
    return expected.length === actual.length && expected.every((number, index) => number === actual[index]);
  }

  async function timeLimit(promise, duration) {
    let timer;
    try {
      return await Promise.race([promise, new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('Translation timed out')), Math.max(1, duration));
      })]);
    } finally { clearTimeout(timer); }
  }

  async function translate(text, deadline) {
    if (typeof text !== 'string' || !text.trim()) return '';
    text = text.trim();
    if (chinese(text)) return text;
    const heading = {'serve':'上桌', 'serve:':'上桌', 'serving':'上桌', 'serving:':'上桌'}[key(text)];
    if (heading) return heading;
    const previous = cached(text);
    if (previous && faithfulNumbers(text, previous)) return previous;
    if (Date.now() >= deadline) return '';
    if (inflight.has(text)) return inflight.get(text);
    const promise = (async () => {
      if (nativePromise) {
        try {
          const native = await timeLimit(nativePromise, Math.min(1500, deadline - Date.now()));
          if (native) {
            const translated = await timeLimit(native.translate(text), Math.min(4000, deadline - Date.now()));
            if (typeof translated === 'string' && chinese(translated) && faithfulNumbers(text, translated)) {
              remember(text, translated); return translated;
            }
          }
        } catch (_) { /* The public translation service remains optional. */ }
      }
      if (Date.now() < remoteFailureUntil || Date.now() >= deadline || new TextEncoder().encode(text).length > 480 || !reserve(text.length)) return '';
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), Math.max(1, Math.min(6000, deadline - Date.now())));
      try {
        const response = await fetch('https://api.mymemory.translated.net/get?' + new URLSearchParams({q:text, langpair:'en|zh-TW'}),
          {method:'GET', mode:'cors', credentials:'omit', referrerPolicy:'no-referrer', signal:controller.signal});
        if (!response.ok) throw new Error('Translation unavailable');
        const data = await response.json();
        if (Number(data.responseStatus) !== 200 || data.quotaFinished) throw new Error('Translation unavailable');
        const translated = typeof data.responseData?.translatedText === 'string' ? decode(data.responseData.translatedText).trim() : '';
        if (!chinese(translated) || !faithfulNumbers(text, translated)) return '';
        remember(text, translated);
        return translated;
      } catch (_) {
        // Do not repeatedly query an unavailable service for every ingredient.
        remoteFailureUntil = Date.now() + 60000;
        return '';
      } finally { clearTimeout(timer); }
    })();
    inflight.set(text, promise);
    try { return await promise; } finally { inflight.delete(text); }
  }

  async function mapLimit(rows, mapper, limit = 3) {
    const result = new Array(rows.length);
    let next = 0;
    await Promise.all(Array.from({length:Math.min(limit, rows.length)}, async () => {
      while (next < rows.length) { const index = next++; result[index] = await mapper(rows[index], index); }
    }));
    return result;
  }

  function dictionaryText(table, text) {
    const normalized = key(text);
    const entry = Object.entries(table).find(([original]) => key(original) === normalized);
    return entry && typeof entry[1] === 'string' ? entry[1] : '';
  }

  async function localizeSearch(found) {
    if (!found || found.source !== 'TheMealDB' || !Array.isArray(found.results)) return found;
    const words = await dictionary(), deadline = Date.now() + 8000;
    const results = await mapLimit(found.results.slice(0, 12), async row => {
      if (!row || typeof row.name !== 'string' || !/^\d{1,10}$/.test(String(row.id))) return row;
      const translated = dictionaryText(words.titles, row.name) || await translate(row.name.slice(0,160), deadline);
      return {...row, ...(translated ? {name_zh:translated} : {})};
    });
    return {...found, results, language:results.every(row => row?.name_zh) ? 'zh-Hant' : results.some(row => row?.name_zh) ? 'partial' : 'original'};
  }

  function chunks(paragraph) {
    const result = [];
    let pending = '';
    for (const token of paragraph.match(/\S+\s*/g) || []) {
      if (new TextEncoder().encode(pending + token).length > 480 && pending) { result.push(pending.trim()); pending = ''; }
      if (new TextEncoder().encode(token).length > 480) { result.push(token.trim()); continue; }
      pending += token;
    }
    if (pending.trim()) result.push(pending.trim());
    return result;
  }

  function measure(text, table) {
    if (typeof text !== 'string') return '';
    let result = text;
    for (const [original, zh] of Object.entries(table).sort((a,b) => b[0].length - a[0].length)) {
      const escaped = original.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      result = result.replace(new RegExp('\\b' + escaped + '\\b', 'gi'), zh);
    }
    return result;
  }

  async function localizeDetail(meal, mealId) {
    if (!meal || meal.source !== 'TheMealDB' || !/^\d{1,10}$/.test(String(mealId)) || !Array.isArray(meal.ingredients)) return meal;
    const words = await dictionary(), deadline = Date.now() + 25000;
    const translatedName = dictionaryText(words.titles, meal.name || '') || await translate(meal.name || '', deadline);
    let complete = Boolean(translatedName);
    const ingredients = await mapLimit(meal.ingredients.slice(0,20), async item => {
      const name = dictionaryText(words.ingredients, item.name || '') || await translate(item.name || '', deadline);
      if (!name) complete = false;
      return {...item, name:name || item.name, measure:measure(item.measure || '', words.units)};
    });
    const originalSteps = typeof meal.instructions === 'string' && meal.instructions.trim()
      ? meal.instructions.trim().split(/[\r\n]+/).filter(Boolean) : (meal.steps || []).filter(step => typeof step === 'string');
    const steps = await mapLimit(originalSteps, async paragraph => {
      const pieces = chunks(paragraph);
      const translated = [];
      for (const piece of pieces) {
        const zh = await translate(piece, deadline);
        if (!zh) complete = false;
        translated.push(zh || piece);
      }
      return translated.join(' ');
    });
    return {...meal, ...(translatedName ? {name_zh:translatedName} : {}), ingredients_zh:ingredients,
      steps_zh:steps, instructions_zh:steps.join('\n\n'), language:complete ? 'zh-Hant' : 'partial'};
  }

  return {prepare, localizeSearch, localizeDetail};
})();
