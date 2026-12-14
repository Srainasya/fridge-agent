"use strict";

// Exercise the real event handlers against a local DOM/API fixture. No pantry
// database, browser, or public network is accessed by these tests.
const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const pageHtml = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
const traceInitiallyHidden = /\bhidden\b/.test(pageHtml.match(/<details\b[^>]*\bid="trace"[^>]*>/i)?.[0] || "");
const navInitiallyHidden = /\bhidden\b/.test(pageHtml.match(/<nav\b[^>]*\bid="primary-nav"[^>]*>/i)?.[0] || "");

const settle = () => new Promise(resolve => setImmediate(resolve));
const viewNames = ["fridge", "inventory", "recipes", "weather", "calendar"];
const defaults = {servings:2, max_buy:1, focus:"", excludes:[]};
const defaultStaples = [
  {name:"白飯", quantity:500, unit:"g", stock_quantity:0, needed:500},
  {name:"雞蛋", quantity:6, unit:"顆", stock_quantity:0, needed:6},
  {name:"食用油", quantity:500, unit:"mL", stock_quantity:0, needed:500},
];
const clone = value => JSON.parse(JSON.stringify(value));
const plan = (options = defaults, dish = "今日家常菜", id = "current-dish") => ({
  options:clone(options), matched:[{id, name:dish, source:"家庭私房菜", minutes:15,
    servings:options.servings, needed:[{name:options.focus || "豆腐", quantity:300, unit:"g"}],
    missing:[], allocated:[], urgent:[], steps:["依食譜煮熟。"]}], closest:null, trace:[],
});

async function harness({deferInitialState = false, withRecipeAgent = false, recipeAgentResult, initialHash = "", previewRows,
  demo = false, FileReader, staples = defaultStaples, session = new Map()} = {}) {
  const elements = new Map(), storage = new Map(), requests = [], answers = [];
  const receiptPlans = [];
  const receiptPreviews = [];
  const recordAnswers = [];
  let pendingPreview;
  const receiptRow = {name:"豆腐", quantity:"300", unit:"g", expiry:"", location:"冷藏"};
  const receiptPreviewRows = previewRows || [receiptRow];
  const receiptEdits = (receiptPreviewRows.length ? receiptPreviewRows : [{}]).map(makeEditRow);
  const viewListeners = new Map();
  const documentListeners = new Map();
  let currentHash = initialHash;
  const location = {
    get hash() { return currentHash; },
    set hash(value) {
      if (value === currentHash) return;
      currentHash = value;
      setImmediate(() => viewListeners.get("hashchange")?.());
    },
  };
  const window = {location, scrollTo() {},
    history:{replaceState(_state, _title, hash) { currentHash = hash; },
      pushState(_state, _title, hash) { currentHash = hash; }},
    addEventListener(name, listener) { viewListeners.set(name, listener); }};
  let advancedPlan;
  let releaseInitialState;
  const initialState = deferInitialState ? new Promise(resolve => { releaseInitialState = resolve; }) : null;
  const text = value => String(value).replace(/<[^>]*>/g, "").replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");
  function makeEditRow(values) {
    const fields = Object.entries({...receiptRow, name:"", quantity:"", unit:""}).map(([field, fallback]) =>
      ({dataset:{field}, value:values[field] ?? fallback, focus() { this.focused = true; }}));
    const row = {
      matches:selector => selector === ".edit-row",
      get previousElementSibling() { return receiptEdits[receiptEdits.indexOf(row) - 1]; },
      get nextElementSibling() { return receiptEdits[receiptEdits.indexOf(row) + 1]; },
      querySelector(selector) {
        return selector === "[data-remove-receipt-row]" ? remove : fields.find(item => selector === `[data-field="${item.dataset.field}"]`);
      },
      querySelectorAll:() => fields,
      remove() { receiptEdits.splice(receiptEdits.indexOf(row), 1); },
    };
    const remove = {disabled:false, closest(selector) { return selector === ".edit-row" ? row : this; }};
    return row;
  }
  function element(selector) {
    if (/^#plan-form\s+button/.test(selector)) selector = "#advanced-send";
    if (/^#ask-form\s+button/.test(selector)) selector = "#send-ask";
    if (!elements.has(selector)) {
      const node = {
        value:selector === "#servings" ? "2" : selector === "#max-buy" ? "1" : selector === "#stock-sort" ? "expiry" : "",
        innerHTML:"", options:[], listeners:{}, attributes:{}, dataset:{},
        hidden:(selector === "#trace" && traceInitiallyHidden) || (selector === "#primary-nav" && navInitiallyHidden),
        disabled:false, open:false, scrollTop:0, scrollHeight:100, focused:false,
        addEventListener(name, handler) { (this.listeners[name] ||= []).push(handler); },
        dispatch(name, overrides = {}) {
          const event = {type:name, target:this, currentTarget:this, defaultPrevented:false,
            preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...overrides};
          for (const handler of this.listeners[name] || []) handler(event);
          return event;
        },
        click() { if (!this.disabled) return this.dispatch("click"); },
        requestSubmit(submitter) { return this.dispatch("submit", {submitter:submitter || element("#send-ask")}); },
        replaceChildren(...items) { this.options = items; this.innerHTML = ""; },
        add(item) { this.options.push(item); },
        setAttribute(name, value) { this.attributes[name] = String(value); },
        getAttribute(name) { return this.attributes[name] ?? null; },
        removeAttribute(name) { delete this.attributes[name]; },
        querySelector(query) {
          if (selector === "#plan-form" && query.includes("button")) return element("#advanced-send");
          return element(selector + " " + query);
        },
        querySelectorAll(query) {
          if (selector === "#edit-form" && query === ".edit-row") return receiptEdits;
          if (selector === "#view-tabs" && query.startsWith("a")) return viewLinks;
          return [];
        },
        contains(target) { return target === this; },
        showModal() { this.open = true; }, close() { this.open = false; },
        focus() { this.focused = true; }, scrollIntoView() {},
        closest(query) {
          if (query.includes("data-chat-prompt") && this.dataset.chatPrompt) return this;
          return {open:false};
        },
      };
      if (selector === "#add-receipt-row") node.parentElement = {insertAdjacentHTML(position, html) {
        assert.equal(position, "beforebegin");
        assert.match(html, /<div class="edit-row">/);
        receiptEdits.push(makeEditRow({}));
      }};
      Object.defineProperty(node, "textContent", {
        get() { return this._text === undefined ? text(this.innerHTML) : this._text; },
        set(value) { this._text = String(value); this.innerHTML = String(value); },
      });
      elements.set(selector, node);
    }
    return elements.get(selector);
  }
  const viewLinks = viewNames.map(name => {
    const link = element(`#tab-${name}`);
    link.setAttribute("href", `#${name}`);
    link.href = `http://localhost/#${name}`;
    link.hash = `#${name}`;
    const menuLink = element(`#nav-${name}`);
    menuLink.setAttribute("href", `#${name}`);
    menuLink.href = link.href;
    menuLink.hash = link.hash;
    return link;
  });
  const response = (value, ok = true) => ({ok, headers:{get:() => "application/json"}, json:async () => value});
  const context = vm.createContext({
    console, URL, Blob, Intl, Date, Map, Set, Number, String, Object, Array, JSON, Promise, AbortController, TextDecoder,
    window, FileReader,
    encodeURIComponent, crypto:{randomUUID:() => "fixture-operation-1234"},
    Option:class { constructor(label, value) { this.text = label; this.value = value; } },
    localStorage:{getItem:key => storage.get(key) ?? null, setItem:(key, value) => storage.set(key, value)},
    sessionStorage:{getItem:key => session.get(key) ?? null, setItem:(key, value) => session.set(key, value)},
    setTimeout:() => 1, clearTimeout() {}, requestAnimationFrame:callback => callback(),
    document:{querySelector:element, querySelectorAll:selector => selector.startsWith("#view-tabs a") ? viewLinks : [],
      addEventListener(name, listener) { documentListeners.set(name, listener); }},
    fetch:async (url, init) => {
      assert(!/^https?:/.test(url), "planner tests must not call a public network");
      const body = init?.body ? JSON.parse(init.body) : undefined;
      requests.push({url, body});
      if (url === "/api/state") {
        if (initialState) await initialState;
        return response({mode:"fixture", demo, today:"2026-12-03", ingredients:["豆腐", "牛肉", "豬肉"],
          staples,
          lots:[], history:[], excludes:[]});
      }
      if (url === "/api/calendar/ask") {
        assert(recordAnswers.length, "each calendar question has a fixture reply");
        return response(recordAnswers.shift());
      }
      if (url.startsWith("/api/calendar")) return response({days:[], events:[]});
      if (url === "/api/recipe-status") return response({agent_mcp:withRecipeAgent});
      if (url === "/api/discover") return response({source:"TheMealDB", live:true, total:1, query:body.ingredient,
        results:[{id:"52773", name:"豆腐測試食譜", url:"https://www.themealdb.com/meal/52773"}]});
      if (url === "/api/agent/recipes") return response(recipeAgentResult || {text:"試試麻婆豆腐 <img src=x>",
        transport:"HTTP MCP", tools_used:["find_public_recipes"]});
      if (url === "/api/demo-receipt") {
        if (pendingPreview) await pendingPreview;
        return response({source:"示範收據", rows:receiptPreviewRows,
          fingerprint:"f".repeat(64), preview_id:"receipt-1", receipt_flow:true});
      }
      if (url === "/api/receipt") {
        assert(receiptPreviews.length, "every photo upload must have an explicit fixture response");
        return response(await receiptPreviews.shift());
      }
      if (url === "/api/add") return response({id:"stored-receipt", title:"入庫 豆腐"});
      if (url === "/api/receipt/plan" || url === "/api/receipt/meal") {
        assert(receiptPlans.length, "every receipt plan must have an explicit fixture response");
        const result = await receiptPlans.shift();
        if (result instanceof Error) throw result;
        return response(result);
      }
      if (url === "/api/preferences") return response({excludes:body.excludes});
      if (url === "/api/plan") return response(advancedPlan || plan());
      if (url === "/api/ask/stream") {
        assert(answers.length, "every chat request must have an explicit fixture response");
        const answer = await answers.shift();
        if (answer instanceof Error) throw answer;
        return answer.headers ? answer : response(answer);
      }
      throw new Error("Unexpected fixture request: " + url);
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "app.js"), "utf8"), context);
  await settle();
  const startupRequests = requests.slice();
  requests.length = 0;
  return {
    element, requests, startupRequests, context, receiptEdits, viewLinks,
    get hash() { return currentHash; },
    navigate(hash) { currentHash = hash; viewListeners.get("hashchange")(); },
    documentEvent(name, overrides = {}) {
      const event = {target:{closest:() => null}, defaultPrevented:false,
        preventDefault() { this.defaultPrevented = true; }, ...overrides};
      documentListeners.get(name)(event);
      return event;
    },
    releaseInitialState() { assert(releaseInitialState, "the initial state request must be deferred"); releaseInitialState(); },
    answer(value) { answers.push(value); },
    recordAnswer(value) { recordAnswers.push(value); },
    receiptPlan(value) { receiptPlans.push(value); },
    receiptPreview(value) { receiptPreviews.push(value); },
    deferPreview() { let release; pendingPreview = new Promise(resolve => { release = resolve; }); return release; },
    defer() { let release; answers.push(new Promise(resolve => { release = resolve; })); return release; },
    setAdvanced(value) { advancedPlan = value; },
    submit(value) {
      if (value !== undefined) element("#ask").value = value;
      return element("#ask-form").requestSubmit(element("#send-ask"));
    },
    key(overrides = {}) { return element("#ask").dispatch("keydown", {key:"Enter", shiftKey:false, isComposing:false, keyCode:13, ...overrides}); },
    askRequests() { return requests.filter(row => row.url === "/api/ask/stream"); },
    history() { return element("#planner-messages").innerHTML; },
  };
}

test("a late receipt preview cannot replace a manual edit", async () => {
  const h = await harness();
  const release = h.deferPreview();
  h.element("#sample").dispatch("click");
  h.element("#manual").dispatch("click");
  release();
  await settle();
  assert.equal(h.element("#dialog-title").textContent, "登記食材");
});

test("recording stock before the first plan reports the saved stock only", async () => {
  const h = await harness({initialHash:"#inventory"});
  h.element("#manual").dispatch("click");
  h.element("#edit-form").requestSubmit();
  await settle();
  assert.match(h.element("#toast").textContent, /入庫 豆腐/);
  assert.doesNotMatch(h.element("#toast").textContent, /晚餐建議已更新/);
  assert(!h.requests.some(row => row.url === "/api/plan"));
  assert.equal(h.hash, "#inventory");
  assert.equal(h.element("#inventory").hidden, false);
});

test("stock changes do not replace the options of a pending user plan", async () => {
  const h = await harness();
  h.answer(plan(defaults));
  h.submit("兩人份");
  await settle();
  const finish = h.defer();
  const latest = {...defaults, servings:3, excludes:["雞蛋"]};
  h.submit("三人份，不吃雞蛋");
  h.element("#manual").dispatch("click");
  h.element("#edit-form").requestSubmit();
  await settle();
  assert(!h.requests.some(row => row.url === "/api/plan"));
  h.setAdvanced(plan(latest, "更新後的晚餐"));
  finish(plan(latest, "這次的晚餐"));
  await settle();
  assert.match(h.history(), /這次的晚餐/);
  assert.deepEqual(h.requests.find(row => row.url === "/api/plan").body, latest);
  assert.match(h.element("#plans").innerHTML, /更新後的晚餐/);
});

test("chat restrictions become lasting preferences only when saved explicitly", async () => {
  const h = await harness();
  h.answer(plan({...defaults, excludes:["雞蛋"]}));
  h.submit("這餐不要雞蛋");
  await settle();
  assert(!h.requests.some(row => row.url === "/api/preferences"));
  h.element("#save-excludes").dispatch("click");
  await settle();
  assert.deepEqual(h.requests.find(row => row.url === "/api/preferences").body, {excludes:["雞蛋"]});
  assert.match(h.element("#preference-status").textContent, /已儲存/);
});

test("calendar ignores a stale date from the previously opened month", async () => {
  const h = await harness({initialHash:"#calendar"});
  h.element("#calendar-next").dispatch("click");
  h.element("#calendar-grid").dispatch("click", {
    target:{closest:()=>({dataset:{calendarDate:"2026-12-25"}})},
  });
  await settle();
  const calendarRequests = h.requests.filter(row => row.url.startsWith("/api/calendar"));
  assert.deepEqual(calendarRequests.map(row => row.url), ["/api/calendar?month=2027-01&day=2027-01-01"]);
  assert.match(h.element("#calendar-grid").innerHTML, /data-calendar-date="2027-01-01" tabindex="0"/);
});

test("the header navigation stays collapsed until requested and dismisses without changing the current view", async () => {
  const h = await harness();
  const button = h.element("#nav-toggle");
  const menu = h.element("#primary-nav");
  const current = h.element("#nav-fridge");
  const buttonMarkup = pageHtml.match(/<button\b[^>]*\bid="nav-toggle"[^>]*>/i)?.[0] || "";
  assert.match(buttonMarkup, /\baria-controls="primary-nav"/);
  assert.match(buttonMarkup, /\baria-expanded="false"/);
  assert(menu.hidden);

  button.dispatch("click");
  assert.equal(menu.hidden, false);
  assert.equal(button.getAttribute("aria-expanded"), "true");
  assert(h.element("#calendar").hidden);
  const chooseCurrent = menu.dispatch("click", {target:{closest:() => current}});
  assert(chooseCurrent.defaultPrevented);
  assert(menu.hidden);
  assert.equal(button.getAttribute("aria-expanded"), "false");
  assert(button.focused);

  button.dispatch("click");
  h.documentEvent("click");
  assert(menu.hidden);
  button.dispatch("click");
  button.focused = false;
  const escape = h.documentEvent("keydown", {key:"Escape"});
  assert(escape.defaultPrevented);
  assert(menu.hidden);
  assert(button.focused);

  button.dispatch("click");
  h.element("#nav-menu").dispatch("focusout", {relatedTarget:h.element("#sample")});
  assert(menu.hidden);
  button.dispatch("click");
  h.navigate("#calendar");
  await settle();
  assert(menu.hidden);
  assert.equal(h.element("#calendar").hidden, false);
});

test("the kitchen calendar uses its own navigation view and loads only while open", async () => {
  const h = await harness();
  const requests = () => h.requests.filter(row => row.url.startsWith("/api/calendar"));
  assert.equal(h.element("#fridge").hidden, false);
  assert.equal(h.element("#calendar").hidden, true);
  assert.equal(h.element("#nav-fridge").getAttribute("aria-current"), "page");
  assert(!h.startupRequests.some(row => row.url.startsWith("/api/calendar")));

  h.navigate("#calendar");
  await settle();
  assert.equal(h.element("#fridge").hidden, true);
  assert.equal(h.element("#calendar").hidden, false);
  assert.equal(h.element("#nav-calendar").getAttribute("aria-current"), "page");
  assert.equal(h.element("#nav-fridge").getAttribute("aria-current"), null);
  assert.equal(h.element("#calendar-title").focused, true);
  assert.equal(requests()[0].url, "/api/calendar?month=2026-12&day=2026-12-03");
  h.element("#calendar-next").dispatch("click");
  await settle();
  assert.equal(requests()[1].url, "/api/calendar?month=2027-01&day=2027-01-01");

  h.navigate("#fridge");
  await h.context.refresh();
  assert.equal(h.element("#calendar").hidden, true);
  assert.equal(h.element("#hero-title").focused, true);
  assert.equal(requests().length, 2);
  h.navigate("#calendar");
  await settle();
  assert.equal(requests()[2].url, requests()[1].url);
});

test("a direct calendar link waits for the pantry date and the inventory has one labeled scroll region", async () => {
  const h = await harness({initialHash:"#calendar", deferInitialState:true});
  assert.equal(h.element("#calendar").hidden, false);
  assert(!h.startupRequests.some(row => row.url.startsWith("/api/calendar")));
  h.element("#calendar-next").dispatch("click");
  h.element("#calendar-today").dispatch("click");
  await settle();
  assert.equal(h.element("#toast").textContent, "");
  h.releaseInitialState();
  await settle();
  assert(h.requests.some(row => row.url === "/api/calendar?month=2026-12&day=2026-12-03"));

  const stock = pageHtml.match(/<div\b[^>]*\bid="stock"[^>]*>/g) || [];
  assert.equal(stock.length, 1);
  assert.match(stock[0], /\btabindex="0"/);
  assert.match(stock[0], /\baria-label="冰箱食材清單"/);
});

test("navigation starts on chat and keeps accepted settings, conversation and draft", async () => {
  const h = await harness();
  const tabs = pageHtml.match(/<nav\b[^>]*\bid="view-tabs"[^>]*>([\s\S]*?)<\/nav>/i)?.[1] || "";
  assert.deepEqual([...tabs.matchAll(/<a\b[^>]*\bhref="#([a-z]+)"/g)].map(match => match[1]), viewNames);
  function checkView(active) {
    for (const view of viewNames) {
      assert.equal(h.element(`#${view}`).hidden, view !== active, `visibility for ${view}`);
      assert.equal(h.element(`#nav-${view}`).getAttribute("aria-current") === "page", view === active);
    }
    assert.deepEqual(h.viewLinks.filter(link => link.getAttribute("aria-current") === "page")
      .map(link => link.getAttribute("href")), [`#${active}`]);
  }
  checkView("fridge");
  const accepted = {...defaults, servings:3, focus:"豆腐", excludes:["雞蛋"]};
  h.answer(plan(accepted, "第一次的豆腐晚餐"));
  h.submit("想用豆腐做三人份，不吃雞蛋");
  await settle();
  const history = h.history();
  const cards = h.element("#plans").innerHTML;
  h.element("#ask").value = "再改成四人份";

  for (const view of ["inventory", "recipes", "weather", "calendar", "fridge"]) {
    h.navigate(`#${view}`);
    await settle();
    checkView(view);
  }
  assert.equal(h.history(), history);
  assert.equal(h.element("#plans").innerHTML, cards);
  assert.equal(h.element("#ask").value, "再改成四人份");
  assert(!h.requests.some(row => row.url === "/api/plan"));

  h.answer(plan({...accepted, servings:4}));
  h.submit();
  await settle();
  assert.deepEqual(h.askRequests().at(-1).body.previous, accepted);
});

test("the recipe view keeps the ingredient search and MCP query separate and retains both results", async () => {
  const h = await harness({withRecipeAgent:true});
  assert(h.element("#recipes").hidden);
  h.navigate("#recipes");
  await settle();
  assert.equal(h.element("#recipes").hidden, false);
  const ingredient = h.element("#external-ingredient");
  ingredient.value = "豆腐";
  ingredient.dispatch("input");
  h.element("#discover-form").dispatch("submit", {submitter:{}});
  await settle();
  assert.deepEqual(h.requests.find(row => row.url === "/api/discover").body, {ingredient:"豆腐"});
  assert.match(h.element("#discover-results").innerHTML, /豆腐測試食譜/);

  const question = h.element("#recipe-agent-question");
  assert.equal(question.disabled, false);
  question.value = "找兩道番茄料理";
  h.element("#recipe-agent-form").dispatch("submit");
  await settle();
  assert.deepEqual(h.requests.find(row => row.url === "/api/agent/recipes").body, {message:"找兩道番茄料理"});
  assert.match(h.element("#recipe-agent-results").innerHTML, /find_public_recipes/);

  for (const view of ["inventory", "recipes"]) {
    h.navigate(`#${view}`);
    await settle();
  }
  assert.equal(ingredient.value, "豆腐");
  assert.equal(question.value, "找兩道番茄料理");
  assert.match(h.element("#discover-results").innerHTML, /豆腐測試食譜/);
  assert.match(h.element("#recipe-agent-results").innerHTML, /find_public_recipes/);
  assert.equal(h.requests.filter(row => row.url === "/api/discover").length, 1);
  assert.equal(h.requests.filter(row => row.url === "/api/agent/recipes").length, 1);
  assert.equal(h.askRequests().length, 0);
});

test("initial loading stays quiet until an explicit request and later stock refresh preserves it", async () => {
  const h = await harness();
  assert.equal(h.startupRequests.filter(row => row.url === "/api/plan").length, 0);
  assert.equal(h.element("#plans").innerHTML, "");
  assert.equal(h.element("#trace-calls").innerHTML, "");
  await h.context.replan();
  assert.equal(h.requests.filter(row => row.url === "/api/plan").length, 0);
  assert.equal(h.element("#plans").innerHTML, "");

  const accepted = {servings:3, max_buy:0, focus:"牛肉", excludes:["雞蛋"]};
  const first = {...plan(accepted, "第一次三人份牛肉"), trace:["讀取已登記庫存", "比對符合條件的菜色"],
    execution:{elapsed_ms:1280, calls:[{tool:"calculate_current_dinner", elapsed_ms:25.4, status:"ok",
      arguments:{servings:3}, result:{name:"<img src=x> 牛肉"}}]}};
  h.answer(first);
  h.submit("三人份，想用牛肉，不吃蛋，不買東西");
  await settle();
  assert.equal(h.askRequests().length, 1);
  assert.match(h.element("#plans").innerHTML, /第一次三人份牛肉/);
  assert.equal(h.element("#trace").hidden, false);
  assert.match(h.element("#trace-steps").innerHTML, /讀取已登記庫存/);
  assert.match(h.element("#trace-overview").textContent, /1.28 秒/);
  assert.match(h.element("#trace-calls").innerHTML, /calculate_current_dinner.*25\.4 ms.*參數.*結果/s);
  assert.match(h.element("#trace-calls").innerHTML, /&lt;img src=x&gt;/);
  assert.doesNotMatch(h.element("#trace-calls").innerHTML, /<img|textarea|<input/);

  h.element("#servings").value = "8";
  h.element("#focus").value = "豬肉";
  h.setAdvanced({...plan(accepted, "庫存更新後的三人份牛肉"), trace:first.trace});
  await h.context.replan();
  const automatic = h.requests.filter(row => row.url === "/api/plan");
  assert.equal(automatic.length, 1);
  assert.deepEqual(automatic[0].body, accepted);
  assert.match(h.element("#plans").innerHTML, /庫存更新後的三人份牛肉/);
});

test("saved staple thresholds render settings and only show below-minimum restock items", async () => {
  const h = await harness({staples:[
    {name:"白飯", quantity:800, unit:"g", stock_quantity:300, needed:500},
    {name:"雞蛋", quantity:6, unit:"顆", stock_quantity:6, needed:0},
    {name:"食用油", quantity:500, unit:"mL", stock_quantity:0, needed:500},
  ]});
  const banner = h.element("#restock-banner");
  assert.equal(banner.hidden, false);
  assert.match(banner.innerHTML, /白飯 還差 500 g/);
  assert.match(banner.innerHTML, /食用油 還差 500 mL/);
  assert.doesNotMatch(banner.innerHTML, /雞蛋/);
  assert.match(h.element("#staple-rows").innerHTML, /白飯/);
  assert.match(h.element("#staple-rows").innerHTML, /data-staple-quantity/);
  assert.doesNotMatch(h.element("#staple-rows").innerHTML, /<select|data-remove-staple/);
});

test("calendar questions keep their own context and show a dated record link", async () => {
  const h = await harness({initialHash:"#calendar"});
  const context = {kind:"inventory", name:"香腸", event_id:"calendar-fixture"};
  const references = [{date:"2026-12-02", target:"event", event_id:context.event_id}];
  const ask = async (message, answer) => {
    h.recordAnswer({answer, context, references,
      execution:{elapsed_ms:3, calls:[{tool:"find_inventory_events", arguments:{name:"香腸"}, result:{answer}, elapsed_ms:2}]}});
    h.element("#record-question").value = message;
    h.element("#record-chat-form").dispatch("submit");
    await settle();
  };
  await ask("上次買香腸是什麼時候？", "2026/12/02 入庫");
  await ask("那次有多少？", "入庫 200 g");
  const requests = h.requests.filter(row => row.url === "/api/calendar/ask");
  assert.equal(requests.length, 2);
  assert.equal(requests[0].body.conversation_id, requests[1].body.conversation_id);
  assert.deepEqual(requests[1].body.previous, context);
  assert.match(h.element("#record-chat-messages").innerHTML, /data-record-date="2026-12-02"/);
  assert.match(h.element("#record-chat-messages").innerHTML, /入庫 200 g/);
  assert.match(h.element("#record-trace-calls").innerHTML, /find_inventory_events/);
  assert.equal(h.askRequests().length, 0);
});

test("Enter submits a message and appends user and assistant conversation", async () => {
  const h = await harness();
  h.element("#ask").value = "兩人份，想用牛肉";
  h.answer(plan({...defaults, focus:"牛肉"}, "蔥香牛肉"));
  const key = h.key();
  assert.equal(key.defaultPrevented, true);
  await settle();
  assert.equal(h.askRequests().length, 1);
  assert.equal(h.askRequests()[0].body.message, "兩人份，想用牛肉");
  assert.match(h.history(), /chat-user/);
  assert.match(h.history(), /兩人份，想用牛肉/);
  assert.match(h.history(), /chat-assistant/);
  assert.match(h.history(), /蔥香牛肉/);
  assert.equal(h.element("#ask").value, "");
});

test("dinner chat displays real stream fragments, then restores the transcript and session on reload", async () => {
  const saved = new Map();
  const h = await harness({session:saved});
  let stream;
  const body = new ReadableStream({start(controller) { stream = controller; }});
  const encode = event => new TextEncoder().encode(JSON.stringify(event) + "\n");
  h.answer({ok:true, headers:{get:() => "application/x-ndjson"}, body});
  h.submit("今晚只有電鍋，想用豆腐");
  const first = encode({type:"text", text:"先用豆腐。"});
  for (let offset = 0; offset < first.length; offset += 4) stream.enqueue(first.slice(offset, offset + 4));
  await settle();
  assert.equal(h.element("#planner-stream-text").textContent, "先用豆腐。");
  assert.equal(h.element("#planner-stream-reply").hidden, false);
  assert.equal(h.element("#send-ask").disabled, true);
  assert.doesNotMatch(h.history(), /先用豆腐/);
  stream.enqueue(encode({type:"text", text:"用電鍋蒸。"}));
  stream.enqueue(encode({type:"done", result:{...plan(defaults, "清蒸豆腐"), assistant_reply:"先用豆腐。用電鍋蒸。"}}));
  stream.close();
  await settle();
  assert.equal(h.element("#planner-stream-reply").hidden, true);
  assert.equal(h.element("#send-ask").disabled, false);
  assert.match(h.history(), /先用豆腐。用電鍋蒸。/);
  assert.match(h.element("#plans").innerHTML, /清蒸豆腐/);

  const reopened = await harness({session:saved});
  await settle();
  assert.match(reopened.history(), /今晚只有電鍋/);
  reopened.answer(plan());
  reopened.submit("剛剛說要怎麼煮？");
  await settle();
  const followup = reopened.askRequests()[0].body;
  assert.equal(followup.conversation_id, h.askRequests()[0].body.conversation_id);
  assert.match(followup.history[0].text, /只有電鍋/);
  assert.match(followup.history[1].text, /用電鍋蒸/);
  assert(!followup.history.some(turn => turn.text === followup.message));
});

test("dinner chat shows the stock used by each local and public option", async () => {
  const h = await harness();
  const result = plan(defaults, "香菇紅蘿蔔炊飯");
  result.matched[0].stock_used = [{name:"米", quantity:160, unit:"g"}, {name:"香菇", quantity:100, unit:"g"}];
  result.public_suggestions = [{id:"52773", name:"鮭魚燉飯", stock_used:["米"], missing_count:2,
    check_count:0, over_limit:true, report:{rows:[{name:"鮭魚", status:"missing", missing:250, unit:"g"}]}}];
  h.answer(result);
  h.submit("先用家裡有的食材");
  await settle();
  const cards = h.element("#plans").innerHTML;
  assert.match(cards, /會用庫存 米 160 g、香菇 100 g/);
  assert.match(cards, /鮭魚燉飯[\s\S]*超過補買上限[\s\S]*還需準備 鮭魚 250 克/);
  assert.match(cards, /data-public-dish="52773"/);
  assert.match(h.history(), /「香菇紅蘿蔔炊飯」會用到庫存的 米 160 g、香菇 100 g/);
  assert.match(h.history(), /公開食譜「鮭魚燉飯」可用庫存 米/);
});

test("Shift Enter and Chinese IME Enter do not submit accidentally", async () => {
  const h = await harness();
  h.element("#ask").value = "今晚想煮牛肉";
  assert.equal(h.key({shiftKey:true}).defaultPrevented, false);
  assert.equal(h.key({isComposing:true}).defaultPrevented, false);
  assert.equal(h.key({keyCode:229}).defaultPrevented, false);
  h.element("#ask").dispatch("compositionstart");
  assert.equal(h.key().defaultPrevented, false);
  await settle();
  assert.equal(h.askRequests().length, 0);
  h.element("#ask").dispatch("compositionend");
  h.answer(plan({...defaults, focus:"牛肉"}, "清燙牛肉"));
  h.key();
  await settle();
  assert.equal(h.askRequests().length, 1);
});

test("follow-up messages retain accepted options instead of unsent advanced edits", async () => {
  const h = await harness();
  const accepted = {servings:3, max_buy:0, focus:"牛肉", excludes:["雞蛋"]};
  h.answer(plan(accepted, "清燙牛肉"));
  h.submit("三人份，不買東西，不吃蛋，想用牛肉");
  await settle();
  h.element("#servings").value = "8";
  h.element("#max-buy").value = "5";
  h.element("#focus").value = "豬肉";
  h.element("#excludes").value = "花生";
  h.answer(plan({...accepted, servings:4}, "四人份清燙牛肉"));
  h.submit("改成四人份");
  await settle();
  assert.deepEqual(h.askRequests()[1].body.previous, accepted);
  assert.match(h.history(), /三人份，不買東西/);
  assert.match(h.history(), /改成四人份/);
  assert.match(h.history(), /四人份清燙牛肉/);
});

test("a pending request blocks duplicate Enter and submit events", async () => {
  const h = await harness();
  const release = h.defer();
  h.submit("今晚兩人份");
  h.key();
  h.submit();
  await settle();
  assert.equal(h.askRequests().length, 1);
  assert.equal(h.element("#send-ask").disabled, true);
  assert.equal(h.element("#advanced-send").disabled, true);
  assert.equal(h.element("#plans").hidden, true);
  release(plan(defaults, "兩人份家常菜"));
  await settle();
  assert.equal(h.element("#send-ask").disabled, false);
  assert.equal(h.element("#advanced-send").disabled, false);
  assert.equal(h.element("#plans").hidden, false);
});

test("a failed request keeps the draft, shows the error, and permits retry", async () => {
  const h = await harness();
  h.answer(new Error("暫時無法規劃，請重試"));
  h.submit("想用豆腐，不吃蛋");
  await settle();
  assert.equal(h.element("#ask").value, "想用豆腐，不吃蛋");
  assert.match(h.history(), /暫時無法規劃，請重試/);
  assert.equal(h.element("#send-ask").disabled, false);
  h.answer(plan({...defaults, focus:"豆腐", excludes:["雞蛋"]}, "清蒸豆腐"));
  h.key();
  await settle();
  assert.equal(h.askRequests().length, 2);
  assert.equal(h.element("#ask").value, "");
  assert.match(h.history(), /清蒸豆腐/);
});

test("typing another draft while waiting does not lose that text on success", async () => {
  const h = await harness();
  const release = h.defer();
  h.submit("先幫我排兩人份");
  await settle();
  h.element("#ask").value = "接著改成三人份";
  release(plan(defaults, "兩人份家常菜"));
  await settle();
  assert.equal(h.element("#ask").value, "接著改成三人份");
});

test("advanced planning remains available through its original form", async () => {
  const h = await harness();
  const selected = {servings:4, max_buy:0, focus:"牛肉", excludes:["雞蛋"]};
  h.element("#servings").value = "4";
  h.element("#max-buy").value = "0";
  h.element("#focus").value = "牛肉";
  h.element("#excludes").value = "雞蛋";
  h.setAdvanced(plan(selected, "四人份私房牛肉"));
  h.element("#plan-form").requestSubmit(h.element("#advanced-send"));
  await settle();
  const sent = h.requests.find(row => row.url === "/api/plan");
  assert(sent);
  assert.equal(sent.body.servings, 4);
  assert.equal(sent.body.max_buy, 0);
  assert.equal(sent.body.focus, "牛肉");
  assert.equal(h.askRequests().length, 0);
  assert.match(h.element("#plans").innerHTML, /四人份私房牛肉/);
});

test("conversation snapshots contain summaries while actions belong only to the latest plan", async () => {
  const h = await harness();
  h.answer(plan(defaults, "第一次豆腐料理", "old-dish"));
  h.submit("幫我排晚餐");
  await settle();
  h.answer(plan({...defaults, servings:3}, "第二次牛肉料理", "new-dish"));
  h.submit("改三人份");
  await settle();
  assert.match(h.history(), /第一次豆腐料理/);
  assert.match(h.history(), /第二次牛肉料理/);
  assert.doesNotMatch(h.history(), /data-dish|data-meal|data-alternative-focus|id=["']cook/);
  assert.match(h.element("#plans").innerHTML, /data-dish="new-dish"/);
  assert.doesNotMatch(h.element("#plans").innerHTML, /old-dish/);
  assert(!h.requests.some(row => row.url === "/api/cook" || row.url === "/api/add"));
});

test("automatic replanning keeps accepted conversation settings instead of unsent advanced drafts", async () => {
  const h = await harness();
  const accepted = {servings:3, max_buy:0, focus:"牛肉", excludes:["雞蛋"]};
  h.answer(plan(accepted, "三人份清燙牛肉"));
  h.submit("三人份，想用牛肉，不吃蛋，不補買");
  await settle();
  h.element("#servings").value = "8";
  h.element("#max-buy").value = "5";
  h.element("#focus").value = "豬肉";
  h.element("#excludes").value = "花生";
  h.setAdvanced(plan(accepted, "庫存更新後的清燙牛肉"));
  // Stock edits/imports call the same no-argument replan helper after refresh.
  await h.context.replan();
  const automatic = h.requests.filter(row => row.url === "/api/plan").at(-1);
  assert(automatic);
  assert.deepEqual(automatic.body, accepted);
  assert.match(h.element("#plans").innerHTML, /庫存更新後的清燙牛肉/);
});

test("a late initial refresh cannot replace the user's first conversation with defaults", async () => {
  const h = await harness({deferInitialState:true});
  const first = {servings:3, max_buy:0, focus:"牛肉", excludes:["雞蛋"]};
  h.answer(plan(first, "先收到的三人份牛肉", "first-chat-dish"));
  h.submit("三人份牛肉，不吃蛋，不買東西");
  await settle();
  assert.match(h.element("#plans").innerHTML, /first-chat-dish/);
  h.releaseInitialState();
  await settle();
  assert.equal(h.requests.filter(row => row.url === "/api/plan").length, 0);
  assert.match(h.element("#plans").innerHTML, /first-chat-dish/);
  assert.doesNotMatch(h.element("#plans").innerHTML, /今日家常菜/);
  h.answer(plan({...first, servings:4}, "四人份牛肉"));
  h.submit("改四人份");
  await settle();
  assert.deepEqual(h.askRequests()[1].body.previous, first);
});

test("inventory receipt preview waits for confirmation, then returns the resulting dinner to chat", async () => {
  const h = await harness({demo:true});
  const accepted = {servings:3, max_buy:0, focus:"牛肉", excludes:["雞蛋"]};
  h.answer(plan(accepted));
  h.submit("三人份牛肉，不吃蛋，不補買");
  await settle();
  h.element("#servings").value = "8";
  const history = h.history();
  h.navigate("#inventory");
  await settle();
  assert.equal(h.element("#inventory").hidden, false);
  assert.equal(h.element("#sample").hidden, false);
  h.element("#sample").dispatch("click");
  await settle();
  assert.match(h.element("#dialog-body").innerHTML, /確認入庫並規劃晚餐/);
  assert(!h.requests.some(row => ["/api/add", "/api/receipt/plan"].includes(row.url)));

  h.receiptPlan({...plan(accepted, "入庫後的料理"), advisor_note:"先將豆腐瀝乾。<img src=x>"});
  h.element("#edit-form").dispatch("submit", {submitter:{}});
  h.element("#edit-form").dispatch("submit", {submitter:{}});
  await settle();
  await settle();
  const followup = h.requests.filter(row => ["/api/add", "/api/receipt/plan"].includes(row.url));
  assert.deepEqual(followup.map(row => row.url), ["/api/add", "/api/receipt/plan"]);
  assert.equal(followup[0].body.fingerprint, "f".repeat(64));
  assert.deepEqual(followup[0].body.rows.map(row => row.name), ["豆腐"]);
  assert.deepEqual(followup[1].body, {event_id:"stored-receipt", options:accepted});
  assert.equal(h.element("#dialog").open, false);
  assert.equal(h.hash, "#fridge");
  assert.equal(h.element("#fridge").hidden, false);
  assert.equal(h.element("#inventory").hidden, true);
  assert(h.history().startsWith(history));
  assert.match(h.element("#plans").innerHTML, /入庫後的料理/);
  assert.match(h.history(), /先將豆腐瀝乾。&lt;img src=x&gt;/);
  assert.doesNotMatch(h.history(), /<img src=x>/);
});

test("a completed receipt plan does not pull the user out of a newly selected view", async () => {
  const h = await harness({initialHash:"#inventory", demo:true});
  h.element("#sample").dispatch("click");
  await settle();
  let finish;
  h.receiptPlan(new Promise(resolve => { finish = resolve; }));
  h.element("#edit-form").dispatch("submit", {submitter:{}});
  await settle();
  assert(h.requests.some(row => row.url === "/api/receipt/plan"));
  h.navigate("#recipes");
  finish(plan(defaults, "收據帶來的新晚餐"));
  await settle();
  await settle();
  assert.equal(h.hash, "#recipes");
  assert.equal(h.element("#recipes").hidden, false);
  assert.equal(h.element("#dialog").open, false);
  assert.equal(h.requests.filter(row => row.url === "/api/add").length, 1);
  h.navigate("#fridge");
  assert.match(h.history(), /收據帶來的新晚餐/);
});

test("the receipt meal option first confirms stock, then displays two dishes and one shortage", async () => {
  const h = await harness({initialHash:"#inventory", demo:true});
  h.element("#sample").dispatch("click");
  await settle();
  assert.match(h.element("#dialog-body").innerHTML, /用這張收據排一餐/);
  assert(!h.requests.some(row => ["/api/add", "/api/receipt/meal"].includes(row.url)));
  const dish = (id, name) => ({id, name, minutes:20, source:"家庭食譜", needed:[], steps:["依食譜準備。"]});
  h.receiptPlan({event_id:"stored-receipt", options:defaults, trace:["主助理委派晚餐助理"], meal:{
    main:dish("rice", "香菇炊飯"), side:dish("side", "紅蘿蔔小盤"),
    missing:[{name:"紅蘿蔔", quantity:140, unit:"g"}], needed:[{name:"紅蘿蔔", quantity:340, unit:"g"}],
    receipt_used:["紅蘿蔔"], over_limit:false,
  }});
  h.element("#edit-form").dispatch("submit", {submitter:{id:"plan-receipt-meal"}});
  await settle();
  const posted = h.requests.filter(row => ["/api/add", "/api/receipt/meal", "/api/receipt/plan"].includes(row.url));
  assert.deepEqual(posted.map(row => row.url), ["/api/add", "/api/receipt/meal"]);
  assert.equal(posted[1].body.event_id, "stored-receipt");
  assert.equal(h.hash, "#fridge");
  assert.match(h.element("#plans").innerHTML, /主食 · 香菇炊飯.*配菜 · 紅蘿蔔小盤.*整餐採買清單/);
  assert.equal((h.element("#plans").innerHTML.match(/還缺 140 g/g) || []).length, 1);
  assert.match(h.history(), /兩道合計還缺 紅蘿蔔 140 g/);
});

function photoReaderFixture() {
  const reads = [];
  return {reads, FileReader:class {
    readAsDataURL(file) { reads.push({reader:this, file}); }
  }};
}

test("a photo selected from chat reads and uploads once while both controls are busy", async () => {
  const {reads, FileReader} = photoReaderFixture();
  const h = await harness({initialHash:"#fridge", FileReader});
  const input = h.element("#receipt");
  const chat = h.element("#chat-add-food");
  const chatStatus = h.element("#chat-receipt-status");
  const inventoryStatus = h.element("#receipt-status");
  const originalLabel = "加入食材照片";
  chat.textContent = originalLabel;

  let pickerOpens = 0;
  input.addEventListener("click", () => { pickerOpens++; });
  chat.click();
  assert.equal(pickerOpens, 1);
  const file = {name:"IMG_1721.jpg", size:512 * 1024};
  input.value = "C:\\fakepath\\IMG_1721.jpg";
  input.files = [file];
  input.dispatch("change");
  assert.equal(input.value, "");
  assert.equal(input.disabled, true);
  assert.equal(chat.disabled, true);
  assert.equal(chat.textContent, "辨識照片中…");
  assert.equal(chatStatus.textContent, "正在讀取照片…");
  assert.equal(inventoryStatus.textContent, chatStatus.textContent);
  assert.equal(reads.length, 1);
  assert.equal(reads[0].file, file);
  chat.click();
  assert.equal(pickerOpens, 1);
  assert(!h.requests.some(row => row.url === "/api/receipt"));

  let finish;
  h.receiptPreview(new Promise(resolve => { finish = resolve; }));
  const reader = reads[0].reader;
  reader.result = "data:image/jpeg;base64,/9j/2Q==";
  reader.onload();
  await settle();
  assert.equal(input.disabled, true);
  assert.equal(chat.disabled, true);
  assert.equal(chat.textContent, "辨識照片中…");
  assert.match(chatStatus.textContent, /正在辨識照片/);
  assert.equal(inventoryStatus.textContent, chatStatus.textContent);
  assert.deepEqual(h.requests.filter(row => row.url === "/api/receipt").map(row => row.body),
    [{name:"IMG_1721.jpg", base64:"/9j/2Q=="}]);
  assert.equal(h.element("#dialog").open, false);

  finish({source:"本機照片辨識", rows:[{name:"豆腐", quantity:300, unit:"g"}], receipt_flow:true,
    fingerprint:"a".repeat(64), preview_id:"receipt-photo-fixture"});
  await settle();
  assert.equal(input.disabled, false);
  assert.equal(chat.disabled, false);
  assert.equal(chat.textContent, originalLabel);
  assert.equal(chatStatus.hidden, true);
  assert.equal(inventoryStatus.hidden, true);
  assert.equal(h.element("#dialog-title").textContent, "本機照片辨識");
  assert.match(h.element("#dialog-body").innerHTML, /data:image\/jpeg;base64,\/9j\/2Q==/);
  assert.match(h.element("#dialog-body").innerHTML, /確認入庫並規劃晚餐/);
  assert(!h.requests.some(row => ["/api/add", "/api/receipt/plan"].includes(row.url)));
});

test("photo reader failures restore both upload controls and retain the error", async () => {
  for (const [event, message] of [["onerror", "讀取檔案失敗。"],
    ["onabort", "檔案讀取已中斷，請重新選擇照片。"]]) {
    const {reads, FileReader} = photoReaderFixture();
    const h = await harness({initialHash:"#fridge", FileReader});
    const chat = h.element("#chat-add-food");
    const input = h.element("#receipt");
    chat.textContent = "加入食材照片";
    input.files = [{name:"receipt.jpg", size:1024}];
    input.dispatch("change");
    assert.equal(chat.disabled, true, event);
    assert.equal(input.disabled, true, event);
    reads[0].reader[event]();
    await settle();

    assert.equal(chat.disabled, false, event);
    assert.equal(input.disabled, false, event);
    assert.equal(chat.textContent, "加入食材照片", event);
    h.navigate("#inventory");
    const inventoryStatus = h.element("#receipt-status");
    assert.equal(inventoryStatus.hidden, false, event);
    assert.equal(inventoryStatus.textContent, message, event);
    h.navigate("#fridge");
    const chatStatus = h.element("#chat-receipt-status");
    assert.equal(chatStatus.hidden, false, event);
    assert.equal(chatStatus.textContent, message, event);
    assert.equal(h.element("#dialog").open, false, event);
    assert(!h.requests.some(row => row.url === "/api/receipt"), event);
  }
});

test("an oversized photo reports the same persistent upload error in chat and inventory", async () => {
  const h = await harness({initialHash:"#fridge"});
  const input = h.element("#receipt");
  input.files = [{name:"oversized.png", size:4 * 1024 * 1024 + 1}];
  input.dispatch("change");
  await settle();

  for (const view of ["fridge", "inventory", "fridge"]) {
    h.navigate(`#${view}`);
    const chatStatus = h.element("#chat-receipt-status");
    const inventoryStatus = h.element("#receipt-status");
    assert.equal(h.element(`#${view}`).hidden, false);
    assert.equal(chatStatus.hidden, false);
    assert.equal(inventoryStatus.hidden, false);
    assert.equal(chatStatus.textContent, "請選擇 4 MB 以內的照片。");
    assert.equal(inventoryStatus.textContent, chatStatus.textContent);
  }
  assert.equal(h.element("#chat-open-receipt-preview").hidden, true);
  assert(!h.requests.some(row => row.url === "/api/receipt"));
});

test("photo receipt edits can add a missed line and remove an incorrect one before saving", async () => {
  const h = await harness({previewRows:[{name:"豆腐", quantity:null, unit:"g", observed_measure:"3 盒 <img src=x>"},
    {name:"誤辨識", quantity:"2", unit:"顆"}]});
  h.element("#sample").dispatch("click");
  await settle();
  assert.match(h.element("#dialog-body").innerHTML,
    /<input data-field="quantity"[^>]+value=""><small class="meta">原文份量 3 盒 &lt;img src=x&gt;<\/small>/);
  assert.doesNotMatch(h.element("#dialog-body").innerHTML, /<img src=x>/);
  const existing = h.receiptEdits[0];
  existing.querySelector('[data-field="quantity"]').value = "350";
  h.element("#add-receipt-row").dispatch("click");
  const added = h.receiptEdits[2];
  assert(added.querySelector('[data-field="name"]').focused);
  added.querySelector('[data-field="name"]').value = "番茄";
  added.querySelector('[data-field="quantity"]').value = "200";
  added.querySelector('[data-field="unit"]').value = "g";
  const incorrect = h.receiptEdits[1].querySelector("[data-remove-receipt-row]");
  h.element("#edit-form").dispatch("click", {target:incorrect});
  assert.deepEqual(h.receiptEdits, [existing, added]);
  assert(!h.requests.some(request => request.url === "/api/add"));

  h.receiptPlan(plan(defaults));
  h.element("#edit-form").dispatch("submit", {submitter:{}});
  await settle();
  const saves = h.requests.filter(request => request.url === "/api/add");
  assert.equal(saves.length, 1);
  assert.equal(saves[0].body.fingerprint, "f".repeat(64));
  assert(saves[0].body.rows.every(row => !Object.hasOwn(row, "observed_measure")));
  assert.deepEqual(saves[0].body.rows.map(({name, quantity, unit}) => [name, quantity, unit]),
    [["豆腐", "350", "g"], ["番茄", "200", "g"]]);
});

test("photo recovery starts with one required blank row and keeps the same row limits as add", async () => {
  const h = await harness({previewRows:[]});
  h.element("#sample").dispatch("click");
  await settle();
  assert.match(h.element("#dialog-body").innerHTML, /請依照片補登食材/);
  assert.match(h.element("#dialog-body").innerHTML, /<select required data-field="unit"><option value="" selected disabled>/);
  assert.equal(h.receiptEdits.length, 1);
  const removeOnly = h.receiptEdits[0].querySelector("[data-remove-receipt-row]");
  assert(removeOnly.disabled);
  h.element("#edit-form").dispatch("click", {target:removeOnly});
  assert.equal(h.receiptEdits.length, 1);

  const add = h.element("#add-receipt-row");
  for (let number = 1; number < 27; number++) add.dispatch("click");
  assert.equal(h.receiptEdits.length, 25);
  assert(add.disabled);
  assert(!h.requests.some(request => request.url === "/api/add"));

  const csv = await harness();
  csv.context.showPreview({source:"CSV 食材清單", rows:[{name:"豆腐", quantity:300, unit:"g"}], preview_id:"csv-fixture"});
  assert.doesNotMatch(csv.element("#dialog-body").innerHTML, /補登食材|移除此項/);
});

test("a failed receipt plan can retry without adding food twice", async () => {
  const h = await harness();
  h.element("#sample").dispatch("click");
  await settle();
  h.receiptPlan(new Error("晚餐暫時無法規劃"));
  h.element("#edit-form").dispatch("submit", {submitter:{}});
  await settle();
  assert.equal(h.element("#dialog").open, true);
  assert.equal(h.element("#retry-receipt-plan").hidden, false);
  assert.match(h.element("#receipt-plan-feedback").textContent, /食材已入庫/);

  h.receiptPlan(plan(defaults, "成功重新規劃"));
  h.element("#retry-receipt-plan").dispatch("click");
  await settle();
  assert.equal(h.requests.filter(row => row.url === "/api/add").length, 1);
  assert.equal(h.requests.filter(row => row.url === "/api/receipt/plan").length, 2);
  assert.match(h.element("#plans").innerHTML, /成功重新規劃/);
});

test("the recipe agent sends only the typed request and shows actual MCP tools", async () => {
  const h = await harness({initialHash:"#recipes", withRecipeAgent:true});
  const question = h.element("#recipe-agent-question");
  assert.equal(question.disabled, false);
  question.value = "想查兩道豆腐料理";
  h.element("#recipe-agent-form").dispatch("submit");
  await settle();
  assert.deepEqual(h.requests.find(row => row.url === "/api/agent/recipes").body,
    {message:"想查兩道豆腐料理"});
  assert.match(h.element("#recipe-agent-results").innerHTML, /試試麻婆豆腐 &lt;img src=x&gt;/);
  assert.match(h.element("#recipe-agent-results").innerHTML, /HTTP MCP.*find_public_recipes/);
  assert.doesNotMatch(h.element("#recipe-agent-results").innerHTML, /MCP 呼叫明細/);
});

test("remote MCP results expose both argument forms when a value is normalized", async () => {
  const h = await harness({initialHash:"#recipes", withRecipeAgent:true, recipeAgentResult:{text:"傳回食譜",
    transport:"遠端 HTTP MCP", tools_used:["search", "detail"], mcp_host:"recipes.example.org",
    tool_calls:[{name:"search", arguments:{query:"番茄 <img src=x>", limit:2},
      sent_arguments:{query:"tomato", limit:2, note:"<script>"}}, {name:"detail", arguments:{id:"1"}}]}});
  h.element("#recipe-agent-question").value = "找兩道番茄料理";
  h.element("#recipe-agent-form").dispatch("submit");
  await settle();
  const html = h.element("#recipe-agent-results").innerHTML;
  assert.match(html, /<summary>MCP 呼叫明細<\/summary>/);
  assert.match(html, /<code>recipes\.example\.org<\/code>/);
  assert.match(html, /<code>search<\/code><div class="meta">模型產生的參數<\/div><pre>[\s\S]*?&quot;query&quot;: &quot;番茄 &lt;img src=x&gt;&quot;/);
  assert.match(html, /送到 MCP 的參數<\/div><pre>[\s\S]*?&quot;query&quot;: &quot;tomato&quot;/);
  assert.match(html, /&quot;limit&quot;: 2/);
  assert.match(html, /&quot;note&quot;: &quot;&lt;script&gt;&quot;/);
  assert.match(html, /<code>detail<\/code><pre>/);
  assert.doesNotMatch(html, /<img src=x>|<script>/);
});
