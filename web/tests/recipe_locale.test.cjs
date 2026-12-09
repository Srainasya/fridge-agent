"use strict";

// Pure VM fixtures: no browser, public service or household database is accessed.
const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const code = fs.readFileSync(path.join(__dirname, "..", "recipe_locale.js"), "utf8");
const NOW = Date.parse("2026-12-03T01:00:00Z");
const STORE = "fridge-recipe-zh-v1";
const BUDGET = "fridge-recipe-translation-budget-v1";
const words = {
  titles: {"Beef stew":"家常燉牛肉"},
  ingredients: {Beef:"牛肉", Onion:"洋蔥"},
  units: {tablespoons:"大匙", tablespoon:"大匙", tbsp:"大匙", tsp:"茶匙", cups:"杯", cup:"杯", kg:"公斤", g:"公克", ml:"毫升"},
};
const plain = value => JSON.parse(JSON.stringify(value));
const response = data => ({ok:true, json:async () => data});
const translated = text => response({responseStatus:200, quotaFinished:false, responseData:{translatedText:text}});
const remoteText = text => "譯文：" + text;
const publicSearch = name => ({source:"TheMealDB", live:true, query:"牛肉", results:[{
  id:"52772", name, url:"https://www.themealdb.com/meal/52772", source:"TheMealDB",
}]});
const publicDetail = (overrides = {}) => ({id:"52772", name:"Beef stew", source:"TheMealDB",
  url:"https://recipes.example/original-recipe", ingredients:[{name:"Beef", measure:"300 g"}],
  instructions:"Simmer for 12 minutes.", ...overrides});

function harness({dictionary = words, data = new Map(), nativeTranslator} = {}) {
  const requests = [], timers = new Map();
  let clock = NOW, timerId = 0;
  let service = async url => translated(remoteText(new URL(url).searchParams.get("q")));
  class FixtureDate extends Date {
    constructor(...args) { super(...(args.length ? args : [clock])); }
    static now() { return clock; }
  }
  const storage = {getItem:key => data.get(key) ?? null, setItem:(key, value) => data.set(key, value)};
  const context = vm.createContext({URL, URLSearchParams, TextEncoder, AbortController,
    Date:FixtureDate, localStorage:storage, Translator:nativeTranslator,
    setTimeout:(fn, delay) => { const id = ++timerId; timers.set(id, {fn, due:clock + delay}); return id; },
    clearTimeout:id => timers.delete(id),
    fetch:async (url, options) => {
      requests.push({url:String(url), options});
      if (url === "/recipe-zh.json") return response(dictionary);
      assert.equal(new URL(url).origin, "https://api.mymemory.translated.net");
      return service(String(url), options);
    },
  });
  vm.runInContext(code, context);
  return {api:context.RecipeLocale, data, storage, requests, timers,
    remote:() => requests.filter(row => row.url !== "/recipe-zh.json"),
    setService:fn => {service = fn;},
    advance:ms => {
      clock += ms;
      for (const [id, timer] of [...timers]) if (timer.due <= clock) {timers.delete(id); timer.fn();}
    },
  };
}

test("dictionary titles take precedence and normalize case and whitespace without changing API fields", async () => {
  const nativeCalls = [];
  const h = harness({nativeTranslator:{availability:async () => "available", create:async () => ({translate:async text => {
    nativeCalls.push(text); return "其他翻譯";
  }})}});
  h.api.prepare();
  const source = publicSearch("  BEEF   STEW ");
  const snapshot = plain(source);
  const result = await h.api.localizeSearch(source);
  assert.equal(result.results[0].name_zh, "家常燉牛肉");
  assert.equal(result.results[0].name, source.results[0].name);
  assert.equal(result.results[0].id, "52772");
  assert.equal(result.results[0].url, source.results[0].url);
  assert.equal(result.language, "zh-Hant");
  assert.deepEqual(plain(source), snapshot);
  assert.equal(nativeCalls.length, 0);
  assert.equal(h.remote().length, 0);
});

test("detail has Chinese title, ingredient and step sidecars while the original record stays intact", async () => {
  const h = harness();
  h.setService(async url => {
    const text = new URL(url).searchParams.get("q");
    const lookup = {Courgettes:"櫛瓜", "Simmer for 12 minutes.":"小火煮12分鐘。"};
    assert(Object.hasOwn(lookup, text));
    return translated(lookup[text]);
  });
  const source = publicDetail({ingredients:[{name:"BEEF", measure:"300 g"}, {name:"Courgettes", measure:"1/2 cup"}]});
  const snapshot = plain(source);
  const result = await h.api.localizeDetail(source, "52772");
  assert.equal(result.name_zh, "家常燉牛肉");
  assert.deepEqual(plain(result.ingredients_zh), [{name:"牛肉", measure:"300 公克"}, {name:"櫛瓜", measure:"1/2 杯"}]);
  assert.deepEqual(plain(result.steps_zh), ["小火煮12分鐘。"]);
  assert.equal(result.instructions_zh, "小火煮12分鐘。");
  assert.equal(result.language, "zh-Hant");
  for (const key of ["name", "id", "url", "instructions", "ingredients"]) assert.deepEqual(plain(result[key]), snapshot[key]);
  assert.deepEqual(plain(source), snapshot);
});

test("measure localization changes known units only and preserves every quantity", async () => {
  const h = harness();
  const measure = "1 1/2 TBSP + 0.25 cups, 300 g + 2 kg; to taste";
  const result = await h.api.localizeDetail(publicDetail({instructions:"", ingredients:[{name:"Beef", measure}]}), "52772");
  const localized = result.ingredients_zh[0].measure;
  assert.equal(localized, "1 1/2 大匙 + 0.25 杯, 300 公克 + 2 公斤; to taste");
  assert.deepEqual(localized.match(/\d+(?:[.,/]\d+)*/g), measure.match(/\d+(?:[.,/]\d+)*/g));
  assert.equal(result.ingredients[0].measure, measure);
  assert.equal(h.remote().length, 0);
});

test("MyMemory receives only public recipe text as bounded GET queries without credentials or private metadata", async () => {
  const h = harness({dictionary:{titles:{}, ingredients:{}, units:{}}});
  const secret = "PRIVATE_CHAT_OR_KEY_SENTINEL";
  const source = publicDetail({name:"Public garden plate", query:secret, api_key:secret, conversation:[secret],
    ingredients:[{name:"Public courgettes", measure:"300 g"}], instructions:"Bake for 12 minutes."});
  await h.api.localizeDetail(source, "52772");
  const expected = new Set([source.name, source.ingredients[0].name, source.instructions]);
  assert.equal(h.remote().length, 3);
  for (const request of h.remote()) {
    const url = new URL(request.url);
    assert.equal(url.origin, "https://api.mymemory.translated.net");
    assert.equal(url.pathname, "/get");
    assert.deepEqual([...url.searchParams.keys()].sort(), ["langpair", "q"]);
    assert.equal(url.searchParams.get("langpair"), "en|zh-TW");
    const text = url.searchParams.get("q");
    assert(expected.has(text));
    assert(new TextEncoder().encode(text).length <= 480);
    assert(!request.url.includes(secret));
    assert.equal(request.options.method, "GET");
    assert.equal(request.options.credentials, "omit");
    assert.equal(request.options.mode, "cors");
    assert.equal(request.options.referrerPolicy, "no-referrer");
    assert.equal(request.options.body, undefined);
    assert.equal(request.options.headers, undefined);
  }
});

test("successful translation cache survives a fresh VM and can be reused offline", async () => {
  const data = new Map();
  const online = harness({data, dictionary:{}});
  const source = publicSearch("Public herb casserole");
  const first = await online.api.localizeSearch(source);
  assert.equal(online.remote().length, 1);
  assert(first.results[0].name_zh);
  assert(data.get(STORE));
  const offline = harness({data, dictionary:{}});
  offline.setService(async () => {throw new Error("fixture offline");});
  const reused = await offline.api.localizeSearch(source);
  assert.equal(reused.results[0].name_zh, first.results[0].name_zh);
  assert.equal(reused.results[0].name, source.results[0].name);
  assert.equal(offline.remote().length, 0);
});

test("quota exhaustion keeps untranslated originals and reports partial rather than pretending Chinese completion", async () => {
  const h = harness();
  h.setService(async () => response({responseStatus:429, quotaFinished:true,
    responseData:{translatedText:"每日翻譯額度已用完"}}));
  const source = publicDetail({ingredients:[{name:"Unlisted ingredient", measure:"3 oz"}]});
  const result = await h.api.localizeDetail(source, "52772");
  assert.equal(result.name_zh, "家常燉牛肉");
  assert.equal(result.ingredients_zh[0].name, "Unlisted ingredient");
  assert.equal(result.steps_zh[0], source.instructions);
  assert.equal(result.language, "partial");
  assert(!result.instructions_zh.includes("額度"));
  assert.equal(JSON.parse(h.data.get(STORE) || "[]").length, 0);
});

test("remote failures preserve original names, cool down requests and allow a later recovery", async () => {
  const h = harness({dictionary:{}});
  h.setService(async () => {throw new Error("fixture offline");});
  const source = publicSearch("Public unfamiliar dish");
  const result = await h.api.localizeSearch(source);
  assert.equal(result.results[0].name_zh, undefined);
  assert.equal(result.results[0].name, source.results[0].name);
  assert.equal(result.language, "original");
  await h.api.localizeSearch(publicSearch("Another public dish"));
  assert.equal(h.remote().length, 1);
  h.advance(61000);
  h.setService(async () => translated("已恢復的料理翻譯"));
  const retry = await h.api.localizeSearch(source);
  assert.equal(retry.results[0].name_zh, "已恢復的料理翻譯");
  assert.equal(h.remote().length, 2);
});

test("an exhausted local daily budget does not start another remote translation", async () => {
  const h = harness({dictionary:{}});
  h.data.set(BUDGET, JSON.stringify({day:"2026-12-03", used:4500}));
  const result = await h.api.localizeSearch(publicSearch("A public dish"));
  assert.equal(h.remote().length, 0);
  assert.equal(result.results[0].name_zh, undefined);
  assert.equal(result.language, "original");
});

test("a Chinese response that drops a numerical token is rejected, including overlapping numbers", async () => {
  const h = harness();
  h.setService(async () => translated("烤12分鐘。"));
  const source = publicDetail({instructions:"Bake 1 loaf for 12 minutes."});
  const result = await h.api.localizeDetail(source, "52772");
  assert.equal(result.instructions_zh, source.instructions);
  assert.equal(result.language, "partial");
  assert.equal(JSON.parse(h.data.get(STORE) || "[]").length, 0);
});

test("translated instructions cannot add or reorder numbers, including an old cached translation", async () => {
  const source = publicDetail({instructions:"Bake at 180 degrees for 15 minutes."});
  const h = harness();
  h.data.set(STORE, JSON.stringify([{text:source.instructions, zh:"烤 180 度、15 分鐘，再烤 20 分鐘。", at:NOW}]));
  h.setService(async () => translated("先烤 15 分鐘，再把烤箱調到 180 度。"));
  const result = await h.api.localizeDetail(source, "52772");
  assert.equal(result.instructions_zh, source.instructions);
  assert.equal(result.language, "partial");
  assert.equal(h.remote().length, 1);

  const uncached = harness();
  uncached.setService(async () => translated("烤 180 度、15 分鐘，再烤 20 分鐘。"));
  const added = await uncached.api.localizeDetail(source, "52772");
  assert.equal(added.instructions_zh, source.instructions);
  assert.equal(added.language, "partial");
});

test("long instructions are chunked within the UTF-8 limit and retain all step numbers", async () => {
  const h = harness();
  const instructions = Array.from({length:35}, (_, index) =>
    `Stir batch ${1000 + index} for ${2000 + index} seconds, then rest for ${3000 + index} seconds.`).join(" ");
  const result = await h.api.localizeDetail(publicDetail({instructions}), "52772");
  assert(h.remote().length > 1);
  for (const request of h.remote()) assert(new TextEncoder().encode(new URL(request.url).searchParams.get("q")).length <= 480);
  assert.deepEqual(result.instructions_zh.match(/\d+/g), instructions.match(/\d+/g));
  assert.equal(result.instructions, instructions);
  assert.equal(result.language, "zh-Hant");
});

test("chunk limits count UTF-8 bytes rather than characters for accented recipe text and emoji", async () => {
  const h = harness();
  const instructions = Array.from({length:28}, (_, index) =>
    `Mix crème brûlée 🥄 for ${4100 + index} seconds.`).join(" ");
  const result = await h.api.localizeDetail(publicDetail({instructions}), "52772");
  assert(h.remote().length > 1);
  for (const request of h.remote()) {
    const text = new URL(request.url).searchParams.get("q");
    const bytes = new TextEncoder().encode(text).length;
    assert(bytes > text.length);
    assert(bytes <= 480);
  }
  assert.deepEqual(result.instructions_zh.match(/\d+/g), instructions.match(/\d+/g));
  assert.equal(result.instructions, instructions);
  assert.equal(result.language, "zh-Hant");
});

test("an unsplittable oversized token stays original instead of being truncated or sent over the service limit", async () => {
  const h = harness();
  const instructions = "word".repeat(150) + "1234";
  const result = await h.api.localizeDetail(publicDetail({instructions}), "52772");
  assert.equal(result.instructions_zh, instructions);
  assert.equal(result.language, "partial");
  assert.equal(h.remote().length, 0);
});

test("storage read and write failures do not discard a successful current translation", async () => {
  const h = harness({dictionary:{}});
  h.storage.getItem = () => {throw new Error("fixture blocked storage");};
  h.storage.setItem = () => {throw new Error("fixture full storage");};
  const result = await h.api.localizeSearch(publicSearch("A public dish"));
  assert.equal(result.results[0].name_zh, "譯文：A public dish");
  assert.equal(result.language, "zh-Hant");
});

test("native Chinese text is kept as-is and never sent to a translator", async () => {
  const nativeCalls = [];
  const h = harness({nativeTranslator:{availability:async () => "available", create:async () => ({translate:async text => {
    nativeCalls.push(text); return "不該呼叫";
  }})}});
  h.api.prepare();
  const source = publicDetail({name:"蔥香牛肉", ingredients:[{name:"牛肉", measure:"300 公克"}], instructions:"將牛肉煮熟，分成2份。"});
  const result = await h.api.localizeDetail(source, "52772");
  assert.equal(result.name_zh, source.name);
  assert.equal(result.ingredients_zh[0].name, "牛肉");
  assert.equal(result.instructions_zh, source.instructions);
  assert.equal(result.language, "zh-Hant");
  assert.equal(h.remote().length, 0);
  assert.equal(nativeCalls.length, 0);
});

test("an available native translator takes precedence over the public fallback", async () => {
  const nativeCalls = [], capabilities = [];
  const h = harness({dictionary:{}, nativeTranslator:{
    availability:async options => {capabilities.push(plain(options)); return "available";},
    create:async () => ({translate:async text => {nativeCalls.push(text); return "原生中文翻譯";}}),
  }});
  h.api.prepare();
  const result = await h.api.localizeSearch(publicSearch("A public dish"));
  assert.equal(result.results[0].name_zh, "原生中文翻譯");
  assert.deepEqual(nativeCalls, ["A public dish"]);
  assert.deepEqual(capabilities, [{sourceLanguage:"en", targetLanguage:"zh-Hant"}]);
  assert.equal(h.remote().length, 0);
});

test("a stalled native capability check is bounded and falls back to the public translator", {timeout:2000}, async () => {
  const h = harness({dictionary:{}, nativeTranslator:{availability:() => new Promise(() => {}), create:async () => null}});
  h.api.prepare();
  const resultPromise = h.api.localizeSearch(publicSearch("A public dish"));
  await new Promise(resolve => setImmediate(resolve));
  h.advance(1600);
  const result = await resultPromise;
  assert.equal(result.results[0].name_zh, "譯文：A public dish");
  assert.equal(h.remote().length, 1);
});

test("unrelated sources and invalid recipe IDs are returned without translation requests", async () => {
  const h = harness();
  const privateResult = {...publicSearch("Private dinner"), source:"私房菜"};
  assert.equal(await h.api.localizeSearch(privateResult), privateResult);
  const details = publicDetail();
  assert.equal(await h.api.localizeDetail(details, "bad-id"), details);
  assert.equal(h.requests.length, 0);
});
