"use strict";

// Runs the app against an in-memory DOM/API fixture. No kitchen state is read.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const elements = new Map();
const requests = [];
function element(selector) {
  if (!elements.has(selector)) elements.set(selector, {
    value: selector === "#stock-sort" ? "expiry" : "", innerHTML: "", textContent: "",
    options: [], listeners: {},
    addEventListener(name, handler) { this.listeners[name] = handler; },
    replaceChildren(...items) { this.options = items; this.innerHTML = ""; },
    add(item) { this.options.push(item); },
    showModal() { this.open = true; },
    close() { this.open = false; },
    closest() { return {open: false}; },
  });
  return elements.get(selector);
}

const fixtureRecipe = {id: "52772", name: "Real API recipe fixture", source: "TheMealDB",
  name_zh:"家常牛肉燉菜",
  url: "https://www.themealdb.com/meal/52772"};
const fixtureResult = {query: "牛肉", search_term: "beef", source: "TheMealDB", total: 33,
  retrieved: "2026-12-02T00:15:00Z", results: [fixtureRecipe]};
const fixtureDetails = {...fixtureRecipe, live: false, cached: true, cache_status: "stale",
  retrieved: "2026-12-01T12:00:00Z", ingredients: [{name: "Beef", measure: "300 g"}],
  ingredients_zh:[{name:"牛肉", measure:"300 g"}], instructions_zh:"將食材備好後煮熟。", language:"zh-Hant",
  instructions: "The original cooking instructions.", message: "更新未成功，使用先前取得的資料。"};

const context = vm.createContext({
  console, URL, Blob, Intl, Date, Map, Set, Number, String, Object, Array, JSON, Promise, AbortController,
  encodeURIComponent, crypto: {randomUUID: () => "fixture-operation-1234"},
  Option: class { constructor(text, value) { this.text = text; this.value = value; } },
  localStorage: {getItem: () => null, setItem() {}}, setTimeout: () => 1, clearTimeout() {},
  document: {querySelector: element, querySelectorAll: () => [], addEventListener() {}},
  fetch: async (url, init) => {
    requests.push({url, body: init?.body ? JSON.parse(init.body) : undefined});
    const data = url === "/api/state"
      ? {mode: "fixture", today: "2026-12-02", ingredients: [], lots: [], history: [], excludes: []}
      : url.startsWith("/api/calendar") ? {days: [], events: []}
        : url === "/api/details" ? fixtureDetails
          : {options: {servings: 2, max_buy: 1, focus: "", excludes: []}, matched: [], closest: null};
    return {ok: true, headers: {get: () => "application/json"}, json: async () => data};
  },
});
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "app.js"), "utf8"), context);

const settle = () => new Promise(resolve => setImmediate(resolve));
const render = result => context.renderDiscovery(result);
const resultsHtml = () => element("#discover-results").innerHTML;

(async () => {
  await settle();

  render({...fixtureResult, live: true, cached: false});
  assert.match(resultsHtml(), /家常牛肉燉菜/);
  assert.match(resultsHtml(), /共找到 33 道/);
  assert.doesNotMatch(resultsHtml(), /暫時顯示先前的搜尋結果/);
  assert.doesNotMatch(resultsHtml(), /08:15|台北時間|查詢食材|→|TheMealDB|transport|Real API recipe fixture/);

  render({...fixtureResult, live: false, cached: true, cache_status: "stale"});
  assert.match(resultsHtml(), /暫時顯示先前的搜尋結果/);
  assert.match(resultsHtml(), /家常牛肉燉菜/);
  assert.match(resultsHtml(), /共找到 33 道/);
  assert.doesNotMatch(resultsHtml(), /beef|上次取得|台北時間|TheMealDB|本次已向/);

  render({...fixtureResult, live: false, cached: true, cache_status: "fresh"});
  assert.match(resultsHtml(), /暫時顯示先前的搜尋結果/);
  assert.match(resultsHtml(), /家常牛肉燉菜/);

  // The detail keeps its original recipe link and a concise cache indication.
  element("#discover-results").listeners.click({target: {closest: () => ({dataset: {meal: "52772"}})}});
  await settle();
  assert.match(element("#dialog-body").innerHTML, /暫時顯示先前的搜尋結果/);
  assert.match(element("#dialog-body").innerHTML, /牛肉/);
  assert.match(element("#dialog-body").innerHTML, /將食材備好後煮熟/);
  assert.match(element("#dialog-body").innerHTML, /開啟原始食譜/);
  assert.doesNotMatch(element("#dialog-body").innerHTML, /20:00|台北時間|上次取得/);
  assert(requests.some(request => request.url === "/api/details" && request.body.meal_id === "52772"));

  render({...fixtureResult, live: false, cached: true, cache_status: "stale", retrieved: "invalid-date"});
  assert.match(resultsHtml(), /暫時顯示先前的搜尋結果/);
  assert.doesNotMatch(resultsHtml(), /invalid-date/);

  render({...fixtureResult, live: false, cached: false, message: "這次未能取得資料。"});
  assert.match(resultsHtml(), /食譜暫時無法讀取/);
  assert.doesNotMatch(resultsHtml(), /家常牛肉燉菜|暫時顯示先前的搜尋結果/);

  render({...fixtureResult, live: false, cached: false, error_code: "no_results", results: []});
  assert.match(resultsHtml(), /還沒有找到食譜/);
  assert.doesNotMatch(resultsHtml(), /暫時無法讀取/);

  render({...fixtureResult, live: false, cached: false, error_code: "unsupported_query", query: "白花椰菜"});
  assert.match(resultsHtml(), /目前無法用「白花椰菜」搜尋公開食譜/);
  assert.doesNotMatch(resultsHtml(), /暫時無法讀取/);

  render({...fixtureResult, live: false, cached: true, cache_status: "stale", results: []});
  assert.match(resultsHtml(), /暫時顯示先前的搜尋結果/);
  assert.match(resultsHtml(), /還沒有找到食譜/);
  assert.doesNotMatch(resultsHtml(), /家常牛肉燉菜/);

  const page = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
  const attribution = page.match(/<p class="recipe-attribution">[\s\S]*?<\/p>/)?.[0] || "";
  assert.match(attribution, /TheMealDB/);
  assert.match(attribution, /href="https:\/\/www\.themealdb\.com\/?"/);

  console.log("Recipe cache UI checks passed: concise cached states, Traditional Chinese sidecars, original recipe link, section attribution, and empty/unavailable results.");
})().catch(error => { console.error(error); process.exitCode = 1; });
