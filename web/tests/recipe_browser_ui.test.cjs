"use strict";
const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const settle = () => new Promise(resolve => setImmediate(resolve));

function harness(settings = {}) {
  const elements = new Map(), storage = new Map(), requests = [];
  const shortageRequests = [];
  const pendingDetails = new Map();
  const navigation = new Map();
  const window = {location:{hash:"#recipes"}, scrollTo() {},
    addEventListener(name, listener) { navigation.set(name, listener); }};
  let resolveSearch, resolveDetail, resolveSearchLocale, resolveDetailLocale, resolveShortage;
  let deferBeef = settings.deferBeef !== false, deferLookup = false;
  function element(selector) {
    if (!elements.has(selector)) elements.set(selector, {
      value:selector === "#stock-sort" ? "expiry" : "", innerHTML:"", textContent:"", options:[], listeners:{}, attributes:{},
      addEventListener(name, handler) { this.listeners[name] = handler; },
      replaceChildren(...items) { this.options = items; this.innerHTML = ""; },
      add(item) { this.options.push(item); }, showModal() { this.open = true; }, close() { this.open = false; },
      focus() { this.focused = true; },
      setAttribute(name, value) { this.attributes[name] = String(value); },
      getAttribute(name) { return this.attributes[name] ?? null; },
      removeAttribute(name) { delete this.attributes[name]; },
      querySelectorAll() { return []; },
      closest() { return {open:false}; },
    });
    return elements.get(selector);
  }
  const publicResponse = value => ({ok:true, text:async () => JSON.stringify(value)});
  const localizedSearch = result => ({...result, language:"zh-Hant", results:result.results.map(row => ({...row,
    name_zh:result.query === "牛肉" ? "延後完成的牛肉翻譯" : "目前的豆腐料理"}))});
  const locale = {
    async prepare() {},
    localizeSearch(result) {
      if (settings.deferSearchLocale && result.query === "牛肉") {
        return new Promise(resolve => { resolveSearchLocale = () => resolve(localizedSearch(result)); });
      }
      return Promise.resolve(localizedSearch(result));
    },
    localizeDetail(meal) {
      const localized = {...meal, name_zh:"延後完成的豆腐翻譯", ingredients_zh:[{name:"豆腐", measure:"300 g"}],
        instructions_zh:"這是先前料理的繁體中文做法。", language:"zh-Hant"};
      if (settings.deferDetailLocale) return new Promise(resolve => { resolveDetailLocale = () => resolve(localized); });
      return Promise.resolve(localized);
    },
  };
  const context = vm.createContext({
    console, URL, Blob, Intl, Date, Map, Set, Number, String, Object, Array, JSON, Promise, AbortController,
    window,
    encodeURIComponent, crypto:{randomUUID:() => "fixture-operation-1234"},
    Option:class { constructor(text, value) { this.text = text; this.value = value; } },
    localStorage:{getItem:key => storage.get(key) ?? null, setItem:(key, value) => storage.set(key, value)},
    setTimeout:() => 1, clearTimeout() {},
    document:{querySelector:element, querySelectorAll:() => [], addEventListener() {}},
    ...(settings.locale ? {RecipeLocale:locale} : {}),
    fetch:async (url, init) => {
      requests.push(url);
      if (url.startsWith("https://www.themealdb.com/")) {
        if (url.includes("filter.php?i=beef") && deferBeef) return new Promise(resolve => { resolveSearch = resolve; });
        if (url.includes("lookup.php") && deferLookup) return new Promise(resolve => { resolveDetail = resolve; });
        if (url.includes("lookup.php")) return publicResponse({meals:[{idMeal:"52773", strMeal:"Current tofu recipe",
          strInstructions:"Original tofu cooking instructions", strIngredient1:"Tofu", strMeasure1:"300g"}]});
        if (url.includes("filter.php?i=beef")) return publicResponse({meals:[{idMeal:"52772", strMeal:"Current beef recipe"}]});
        return publicResponse({meals:[{idMeal:"52773", strMeal:"Current tofu recipe"}]});
      }
      const body = init?.body ? JSON.parse(init.body) : {};
      const response = value => ({ok:true, headers:{get:() => "application/json"}, json:async () => value});
      if (url === "/api/public-recipe/plan" || (url === "/api/ask/stream" && body.recipe)) {
        shortageRequests.push(body);
        if (settings.oldPlanBackend) return {...response({error:"找不到這個操作。"}), ok:false, status:404};
        const report = response({id:body.recipe.id, name:body.recipe.name,
          rows:[{name:"豆腐", measure:"300g", status:"missing", missing:125, unit:"g"}],
          ...(body.message ? {assistant_reply:"先補 125 g 豆腐。"} : {})});
        if (settings.deferShortage) return new Promise(resolve => { resolveShortage = () => resolve(report); });
        return report;
      }
      if (url === "/api/details" && settings.deferBothDetails) {
        return new Promise(resolve => pendingDetails.set(body.meal_id, value => resolve(response(value))));
      }
      const value = url === "/api/state"
        ? {mode:"fixture", today:"2026-12-02", ingredients:["牛肉", "豆腐"], lots:[], history:[], excludes:[]}
        : url.startsWith("/api/calendar") ? {days:[], events:[]}
          : url === "/api/discover" ? {source:"TheMealDB", live:false, cached:false, query:body.ingredient,
            browser_fallback:{key:"1", search_term:body.ingredient === "牛肉" ? "beef" : "tofu"}}
            : url === "/api/details" ? {source:"TheMealDB", live:false, browser_fallback:{key:"1", meal_id:body.meal_id}}
              : url === "/api/family-recipes" ? {recipes:[{id:"fixture-tofu", name:"家常豆腐", servings:2, minutes:15,
                ingredients:{豆腐:200}, units:{豆腐:"g"}, steps:["拌勻。"]}]}
                : {options:{servings:2, max_buy:1, focus:"", excludes:[]}, matched:[], closest:null};
      return response(value);
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "recipe_browser.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "app.js"), "utf8"), context);
  return {element, requests, shortageRequests, publicResponse, context,
    get hash() { return window.location.hash; },
    navigate(hash) { window.location.hash = hash; navigation.get("hashchange")(); },
    submit(query) {
      element("#external-ingredient").value = query;
      element("#external-ingredient").listeners.input();
      element("#discover-form").listeners.submit({preventDefault() {}, submitter:{}});
    },
    releaseSearch() { assert(resolveSearch, "Public search must have started"); deferBeef = false; resolveSearch(publicResponse({meals:[{idMeal:"52772", strMeal:"Late beef recipe"}]})); },
    deferDetails() { deferLookup = true; },
    releaseDetails() { assert(resolveDetail, "Public detail lookup must have started"); resolveDetail(publicResponse({meals:[{idMeal:"52773", strMeal:"Late detail", strInstructions:"Actual old recipe instructions"}]})); },
    localeSearchPending() { return typeof resolveSearchLocale === "function"; },
    localeDetailPending() { return typeof resolveDetailLocale === "function"; },
    releaseSearchLocale() { assert(resolveSearchLocale, "search localization must have started"); resolveSearchLocale(); },
    releaseDetailLocale() { assert(resolveDetailLocale, "detail localization must have started"); resolveDetailLocale(); },
    releaseShortage() { assert(resolveShortage, "shortage calculation must have started"); resolveShortage(); },
    chooseRecipe(id) { element("#discover-results").listeners.click({target:{closest:() => ({dataset:{meal:id}})}}); },
    finishDetail(id, name) {
      assert(pendingDetails.has(id), "The recipe detail request must have started");
      pendingDetails.get(id)({live:true, source:"TheMealDB", name, ingredients:[], instructions:"Cook."});
    },
  };
}

test("a public recipe offers dinner discussion only after its shortage estimate", async () => {
  const h = harness({locale:true});
  await settle();
  h.submit("豆腐");
  await settle();
  h.chooseRecipe("52773");
  await settle();
  assert.match(h.element("#dialog-body").innerHTML, /試算缺少的食材/);
  assert.match(h.element("#dialog-body").innerHTML, /id="continue-recipe-chat" hidden/);
  assert.equal(h.shortageRequests.length, 0);

  h.element("#calculate-recipe-shortage").listeners.click();
  await settle();
  assert.match(h.element("#recipe-shortage-results").innerHTML, /125 克/);
  assert.equal(h.element("#continue-recipe-chat").hidden, false);
  assert.deepEqual(h.shortageRequests[0].recipe.ingredients[0],
    {name:"Tofu", measure:"300g", label:"豆腐", display_measure:"300 g"});
  assert.equal(h.hash, "#recipes");
  h.element("#continue-recipe-chat").listeners.click();
  h.navigate(h.hash);
  assert.equal(h.hash, "#fridge");
  assert.match(h.element("#plans").innerHTML, /延後完成的豆腐翻譯/);
  assert.match(h.element("#planner-messages").innerHTML, /125 克/);

  h.element("#ask").value = "那還要多少？";
  h.element("#ask-form").listeners.submit({preventDefault() {}});
  await settle();
  assert.equal(h.shortageRequests[1].recipe.id, "52773");
  assert.equal(h.shortageRequests[1].message, "那還要多少？");
  assert.match(h.shortageRequests[1].history[0].text, /延後完成的豆腐翻譯/);
  assert.match(h.element("#planner-messages").innerHTML, /先補 125 g 豆腐/);
  assert(!h.requests.includes("/api/ask"));

  await vm.runInContext("refreshStockPlan()", h.context);
  assert.equal(h.shortageRequests[2].recipe.id, "52773");
  assert.equal(h.shortageRequests[2].message, undefined);
});

test("a late public recipe estimate cannot reopen a closed dialog or send the user to chat", async () => {
  const h = harness({deferShortage:true});
  await settle();
  h.submit("豆腐");
  await settle();
  h.chooseRecipe("52773");
  await settle();
  h.element("#calculate-recipe-shortage").listeners.click();
  await settle();
  h.navigate("#inventory");
  h.releaseShortage();
  await settle();
  assert.equal(h.hash, "#inventory");
  assert.equal(h.element("#dialog").open, false);
  assert.equal(h.element("#recipe-shortage-results").innerHTML, "");
});

test("the recipe estimate explains when the running backend is older than the page", async () => {
  const h = harness({oldPlanBackend:true});
  await settle();
  h.submit("豆腐");
  await settle();
  h.chooseRecipe("52773");
  await settle();
  h.element("#calculate-recipe-shortage").listeners.click();
  await settle();
  assert.match(h.element("#recipe-shortage-status").textContent, /重新啟動冰箱開飯網頁/);
  assert.equal(h.element("#continue-recipe-chat").disabled, true);
  assert.equal(h.hash, "#recipes");
});

test("an older browser fallback never replaces a newer ingredient's results", async () => {
  const h = harness();
  await settle();
  h.submit("牛肉");
  await settle();
  h.submit("豆腐");
  await settle();
  assert.match(h.element("#discover-results").innerHTML, /Current tofu recipe/);
  h.releaseSearch();
  await settle();
  assert.match(h.element("#discover-results").innerHTML, /Current tofu recipe/);
  assert.doesNotMatch(h.element("#discover-results").innerHTML, /Late beef recipe/);
  assert(h.requests.some(url => url.includes("filter.php?i=beef")));
  assert(h.requests.some(url => url.includes("filter.php?i=tofu")));
});

test("a delayed browser detail cannot open after the user changes ingredient", async () => {
  const h = harness();
  await settle();
  h.submit("豆腐");
  await settle();
  h.deferDetails();
  h.element("#discover-results").listeners.click({target:{closest:() => ({dataset:{meal:"52773"}})}});
  await settle();
  h.element("#external-ingredient").value = "牛肉";
  h.element("#external-ingredient").listeners.input();
  h.releaseDetails();
  await settle();
  assert.equal(Boolean(h.element("#dialog").open), false);
  assert.doesNotMatch(h.element("#dialog-body").innerHTML, /Late detail/);
  assert.equal(h.element("#discover-results").innerHTML, "");
});

test("a late recipe translation cannot replace a newer ingredient's localized results", async () => {
  const h = harness({locale:true, deferBeef:false, deferSearchLocale:true});
  await settle();
  h.submit("牛肉");
  await settle();
  assert.equal(h.localeSearchPending(), true);
  h.submit("豆腐");
  await settle();
  assert.match(h.element("#discover-results").innerHTML, /目前的豆腐料理/);
  h.releaseSearchLocale();
  await settle();
  assert.match(h.element("#discover-results").innerHTML, /目前的豆腐料理/);
  assert.doesNotMatch(h.element("#discover-results").innerHTML, /延後完成的牛肉翻譯/);
});

test("public recipe details and shortage controls are available while translating", async () => {
  const h = harness({locale:true, deferDetailLocale:true});
  await settle();
  h.submit("豆腐");
  await settle();
  h.chooseRecipe("52773");
  await settle();
  assert.equal(h.localeDetailPending(), true);
  assert.equal(Boolean(h.element("#dialog").open), true);
  assert.match(h.element("#dialog-body").innerHTML, /正在翻譯，先顯示原文/);
  assert.match(h.element("#dialog-body").innerHTML, /試算缺少的食材/);
  const calculate = h.element("#calculate-recipe-shortage").listeners.click;
  h.releaseDetailLocale();
  await settle();
  assert.equal(h.element("#dialog-title").textContent, "延後完成的豆腐翻譯");
  assert.match(h.element("#public-recipe-copy").innerHTML, /繁體中文做法/);
  assert.equal(h.element("#calculate-recipe-shortage").listeners.click, calculate);
  calculate();
  await settle();
  assert.match(h.element("#recipe-shortage-results").innerHTML, /125 克/);
});

test("a delayed detail translation cannot reopen a closed recipe after the ingredient changes", async () => {
  const h = harness({locale:true, deferDetailLocale:true});
  await settle();
  h.submit("豆腐");
  await settle();
  h.element("#discover-results").listeners.click({target:{closest:() => ({dataset:{meal:"52773"}})}});
  await settle();
  assert.equal(h.localeDetailPending(), true);
  assert.equal(Boolean(h.element("#dialog").open), true);
  vm.runInContext("closeDialog()", h.context);
  h.element("#external-ingredient").value = "牛肉";
  h.element("#external-ingredient").listeners.input();
  h.releaseDetailLocale();
  await settle();
  assert.equal(Boolean(h.element("#dialog").open), false);
  assert.doesNotMatch(h.element("#dialog-body").innerHTML, /延後完成的豆腐翻譯/);
  assert.equal(h.element("#discover-results").innerHTML, "");
});

test("among two details in the same result list only the latest choice may open", async () => {
  const h = harness({deferBothDetails:true});
  await settle();
  h.context.renderDiscovery({live:true, results:[{id:"1", name:"First dish"}, {id:"2", name:"Second dish"}]});
  h.chooseRecipe("1");
  h.chooseRecipe("2");
  h.finishDetail("2", "Second dish");
  await settle();
  assert.equal(h.element("#dialog-title").textContent, "Second dish");
  h.finishDetail("1", "First dish");
  await settle();
  assert.equal(h.element("#dialog-title").textContent, "Second dish");
});

test("an intervening dialog prevents a pending public recipe from taking it over", async () => {
  const h = harness({deferBothDetails:true});
  await settle();
  h.context.renderDiscovery({live:true, results:[{id:"1", name:"Pending dish"}]});
  h.chooseRecipe("1");
  h.context.dialog("Different task", "New dialog content");
  h.finishDetail("1", "Pending dish");
  await settle();
  assert.equal(h.element("#dialog-title").textContent, "Different task");
});

test("a pending recipe detail cannot open after switching to inventory", async () => {
  const h = harness({deferBothDetails:true});
  await settle();
  h.context.renderDiscovery({live:true, results:[{id:"1", name:"Pending dish"}]});
  h.chooseRecipe("1");
  h.navigate("#inventory");
  h.finishDetail("1", "Pending dish");
  await settle();
  assert.equal(h.element("#inventory").hidden, false);
  assert.equal(Boolean(h.element("#dialog").open), false);
});

test("automatic discovery preserves a manually submitted ingredient and its results", async () => {
  const h = harness({deferBeef:false});
  await settle();
  h.submit("豆腐");
  await settle();
  assert.match(h.element("#discover-results").innerHTML, /Current tofu recipe/);
  h.context.renderPlan({options:{servings:2, max_buy:1, focus:"牛肉", excludes:[]}, matched:[], trace:[],
    discovery:{query:"牛肉", live:true, results:[{id:"2", name:"Automatic beef recipe"}]}}, true);
  await settle();
  assert.equal(h.element("#external-ingredient").value, "豆腐");
  assert.match(h.element("#discover-results").innerHTML, /Current tofu recipe/);
  assert.doesNotMatch(h.element("#discover-results").innerHTML, /Automatic beef recipe/);
});

test("MCP source links are clickable with escaped titles and validated destinations", () => {
  const h = harness();
  const html = h.context.recipeAgentAnswer("[<好的來源>](https://www.themealdb.com/meal/123)\n"
    + "https://recipes.example/another。\n[無效](javascript:alert(1))\n[含憑證](https://user:pass@example.org/x)");
  assert.match(html, /<a href="https:\/\/www\.themealdb\.com\/meal\/123"[^>]*>&lt;好的來源&gt;<\/a>/);
  assert.match(html, /<a href="https:\/\/recipes\.example\/another"[^>]*>[^<]+<\/a>。/);
  assert.doesNotMatch(html, /href="javascript:|href="https:\/\/user:pass|<好的來源>/);
});

test("family recipe details can return to the catalog or plan only that recipe", async () => {
  const h = harness();
  await settle();
  h.element("#family-catalog").listeners.click({currentTarget:h.element("#family-catalog")});
  await settle();
  assert.equal(h.element("#dialog-title").textContent, "我家的食譜本");
  const chooseRecipe = () => h.element(".family-recipes").listeners.click({target:{closest:() => ({dataset:{familyRecipe:"0"}})}});
  h.element("#dialog").scrollTop = 181;
  chooseRecipe();
  assert.match(h.element("#dialog-body").innerHTML, /返回食譜本.*用庫存試算這道菜/);
  h.element("#back-to-family").listeners.click();
  assert.equal(h.element("#dialog-title").textContent, "我家的食譜本");
  assert.equal(h.element("#dialog").scrollTop, 181);
  assert.equal(h.element('[data-family-recipe="0"]').focused, true);

  chooseRecipe();
  h.context.renderPlan({options:{servings:4, max_buy:2, focus:"", excludes:["蛋"]}, matched:[], trace:[]});
  const requests = [];
  h.context.sendPlannerRequest = (...args) => requests.push(JSON.parse(JSON.stringify(args)));
  h.element("#plan-family-recipe").listeners.click();
  assert.equal(h.element("#dialog").open, false);
  assert.equal(h.hash, "#fridge");
  assert.deepEqual(requests, [["用目前庫存試算「家常豆腐」", {servings:4, max_buy:2, focus:"", excludes:["蛋"],
    recipe_source:"private", recipe_id:"fixture-tofu"}, "/api/plan"]]);
});
