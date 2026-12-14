"use strict";

// Localize public recipes while keeping original data for calculation and display.
var RecipeLocale = (() => {
  const store = "fridge-recipe-zh-v1";
  const cacheAge = 30 * 24 * 60 * 60 * 1000;
  const maxFragmentBytes = 480;
  const maxBatch = 32;
  const utf8 = new TextEncoder();
  const inFlight = new Map();
  const hasChinese = text => /[\u3400-\u9fff]/.test(text || "");
  const normalize = text => text.trim().toLowerCase().replace(/\s+/g, " ");
  const temperatureAndTime = {
    celsius:"C", "°c":"C", "攝氏":"C", fahrenheit:"F", "°f":"F", "華氏":"F",
    hour:"h", hours:"h", hr:"h", hrs:"h", "小時":"h",
    minute:"m", minutes:"m", min:"m", mins:"m", "分鐘":"m",
    second:"s", seconds:"s", sec:"s", secs:"s", "秒鐘":"s", "秒":"s",
  };
  let dictionary;
  let retryAfter = 0;

  function prepare() {
    if (!dictionary) dictionary = fetch("/recipe-zh.json")
      .then(response => response.ok ? response.json() : {})
      .catch(() => ({}))
      .then(data => {
        const entries = key => new Map(Object.entries(data?.[key] || {})
          .filter(([, value]) => typeof value === "string" && value.trim())
          .map(([word, value]) => [normalize(word), value]));
        const units = entries("units");
        const terms = [...units.keys()].filter(term => /^[a-z ]+$/.test(term))
          .sort((a, b) => b.length - a.length);
        const unitPattern = terms.length ? new RegExp("(?<![A-Za-z])(?:" + terms.join("|") + ")(?![A-Za-z])", "gi") : null;
        return {titles:entries("titles"), ingredients:entries("ingredients"), units, unitPattern};
      });
    return dictionary;
  }

  function faithful(source, translated) {
    const tokens = text => {
      const normalized = text.normalize("NFKC").replaceAll("⁄", "/");
      const numbers = normalized.match(/\d+(?:[.,/]\d+)*/g) || [];
      const units = [...normalized.matchAll(/°\s*[cf]\b|\b(?:celsius|fahrenheit|hours?|hrs?|minutes?|mins?|seconds?|secs?)\b|攝氏|華氏|小時|分鐘|秒鐘|秒/gi)]
        .map(([unit]) => temperatureAndTime[unit.toLowerCase().replace(/\s+/g, "")]);
      return JSON.stringify([numbers, units]);
    };
    return tokens(source) === tokens(translated);
  }

  function valid(source, value) {
    return typeof value === "string" && value.length <= 2 * maxFragmentBytes
      && hasChinese(value) && faithful(source, value);
  }

  function readCache() {
    try {
      const values = JSON.parse(localStorage.getItem(store) || "[]");
      if (!Array.isArray(values)) return new Map();
      const now = Date.now();
      return new Map(values.filter(row => typeof row?.text === "string" && Number.isFinite(row.at)
        && row.at <= now && now - row.at < cacheAge && valid(row.text, row.zh))
        .map(row => [row.text, row]));
    } catch (_) {
      return new Map();
    }
  }

  function writeCache(texts, values) {
    try {
      const cached = readCache();
      const at = Date.now();
      texts.forEach((text, index) => {
        if (values[index] === text) return;
        cached.delete(text);
        cached.set(text, {text, zh:values[index], at});
      });
      localStorage.setItem(store, JSON.stringify([...cached.values()].slice(-256)));
    } catch (_) {
      // Storage can be blocked or full. The current translation is still usable.
    }
  }

  function splitForTranslation(text) {
    if (utf8.encode(text).length <= maxFragmentBytes) return [text];
    const pieces = [];
    let chunk = "";
    for (const word of text.trim().split(/\s+/)) {
      if (utf8.encode(word).length > maxFragmentBytes) return [];
      const next = chunk ? chunk + " " + word : word;
      if (utf8.encode(next).length > maxFragmentBytes) {
        pieces.push(chunk);
        chunk = word;
      } else {
        chunk = next;
      }
    }
    if (chunk) pieces.push(chunk);
    return pieces;
  }

  async function requestBatch(texts) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch("/api/recipe-translate", {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({texts}), signal:controller.signal,
      });
      if (!response.ok) throw new Error("Translation failed");
      const {translations} = await response.json();
      if (!Array.isArray(translations) || translations.length !== texts.length) {
        throw new Error("Unexpected translation response");
      }
      const values = texts.map((text, index) => valid(text, translations[index]) ? translations[index].trim() : text);
      if (values.every((value, index) => value === texts[index])) retryAfter = Date.now() + 15000;
      else writeCache(texts, values);
      return values;
    } catch (_) {
      retryAfter = Date.now() + 15000;
      return texts;
    } finally {
      clearTimeout(timer);
    }
  }

  async function translate(texts) {
    const fragments = texts.map(text => typeof text === "string" && text.trim() && !hasChinese(text)
      ? splitForTranslation(text) : []);
    const unique = [...new Set(fragments.flat())];
    if (!unique.length) return texts;
    const cached = readCache();
    const missing = unique.filter(text => !cached.has(text) && !inFlight.has(text));
    if (Date.now() >= retryAfter) {
      for (let i = 0; i < missing.length; i += maxBatch) {
        const group = missing.slice(i, i + maxBatch);
        const request = requestBatch(group);
        group.forEach((text, index) => {
          inFlight.set(text, request.then(values => values[index]).finally(() => inFlight.delete(text)));
        });
      }
    }
    const values = await Promise.all(unique.map(text => cached.get(text)?.zh || inFlight.get(text) || text));
    const translated = new Map(unique.map((text, index) => [text, values[index]]));
    return texts.map((text, index) => {
      const parts = fragments[index];
      if (!parts.length || parts.some(part => translated.get(part) === part)) return text;
      const value = parts.map(part => translated.get(part)).join(" ");
      return faithful(text, value) ? value : text;
    });
  }

  async function localizeSearch(found) {
    if (!found || found.source !== "TheMealDB" || !Array.isArray(found.results)) return found;
    const {titles} = await prepare();
    const names = await translate(found.results.map(row => row.name_zh || titles.get(normalize(row.name || "")) || row.name));
    const results = found.results.map((row, index) => hasChinese(names[index]) ? {...row, name_zh:names[index]} : row);
    const count = results.filter(row => hasChinese(row.name_zh || row.name)).length;
    return {...found, results, language:count === results.length ? "zh-Hant" : count ? "partial" : "original"};
  }

  async function localizeDetail(meal, mealId) {
    if (!meal || meal.source !== "TheMealDB" || !/^\d{1,10}$/.test(String(mealId))
        || !Array.isArray(meal.ingredients)) return meal;
    const {titles, ingredients, units, unitPattern} = await prepare();
    const originalSteps = typeof meal.instructions === "string" && meal.instructions.trim()
      ? meal.instructions.trim().split(/[\r\n]+/).filter(Boolean)
      : (meal.steps || []).filter(step => typeof step === "string" && step.trim());
    const inputs = [meal.name_zh || titles.get(normalize(meal.name || "")) || meal.name || "",
      ...meal.ingredients.map(item => ingredients.get(normalize(item.name || "")) || item.name || ""),
      ...originalSteps];
    const [name, ...values] = await translate(inputs);
    const localizedIngredients = meal.ingredients.map((item, index) => {
      const measure = item.measure || "";
      return {...item, name:values[index], measure:unitPattern
        ? measure.replace(unitPattern, word => units.get(normalize(word)) || word) : measure};
    });
    const steps = values.slice(localizedIngredients.length);
    const complete = hasChinese(name) && localizedIngredients.every(item => hasChinese(item.name)) && steps.every(hasChinese);
    return {...meal, name_zh:name, ingredients_zh:localizedIngredients, steps_zh:steps,
      instructions_zh:steps.join("\n\n"), language:complete ? "zh-Hant" : "partial"};
  }

  return {prepare, localizeSearch, localizeDetail};
})();
