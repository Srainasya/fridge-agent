"use strict";

const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const code = fs.readFileSync(path.join(__dirname, "..", "recipe_locale.js"), "utf8");
const NOW = Date.parse("2026-12-03T01:00:00Z");
const STORE = "fridge-recipe-zh-v1";
const dictionary = {
  titles: {"Beef stew":"家常燉牛肉"},
  ingredients: {Beef:"牛肉", Onion:"洋蔥"},
  units: {tbsp:"大匙", cups:"杯", cup:"杯", kg:"公斤", g:"公克"},
};
const plain = value => JSON.parse(JSON.stringify(value));
const response = data => ({ok:true, json:async () => data});
const search = name => ({source:"TheMealDB", results:[{id:"52772", name}]});
const detail = (overrides = {}) => ({id:"52772", source:"TheMealDB", name:"Beef stew",
  url:"https://recipes.example/original", ingredients:[{name:"Beef", measure:"300 g"}],
  instructions:"Simmer for 12 minutes.", ...overrides});
const translated = texts => texts.map(text => "譯文 " + text);

function harness({words = dictionary, data = new Map(), service = translated} = {}) {
  const calls = [];
  let now = NOW;
  class FixtureDate extends Date { static now() { return now; } }
  const storage = {getItem:key => data.get(key) ?? null, setItem:(key, value) => data.set(key, value)};
  const ctx = vm.createContext({Date:FixtureDate, TextEncoder, AbortController, setTimeout, clearTimeout,
    localStorage:storage,
    fetch:async (url, options) => {
      if (url === "/recipe-zh.json") return response(words);
      const body = JSON.parse(options.body);
      calls.push({url, options, body});
      const values = await service(body.texts, options);
      return response({translations:values});
    },
  });
  vm.runInContext(code, ctx);
  return {api:ctx.RecipeLocale, data, storage, calls, advance:ms => {now += ms;}};
}

test("known titles are normalized and resolved without an Azure request", async () => {
  const h = harness();
  const source = search(" BEEF  STEW ");
  const before = plain(source);
  const result = await h.api.localizeSearch(source);
  assert.equal(result.results[0].name_zh, "家常燉牛肉");
  assert.equal(result.results[0].name, source.results[0].name);
  assert.equal(result.language, "zh-Hant");
  assert.deepEqual(source, before);
  assert.equal(h.calls.length, 0);
});

test("details preserve originals and translate unknown fields in one batch", async () => {
  const h = harness({service:texts => texts.map(text => ({"Courgettes":"櫛瓜","Simmer for 12 minutes.":"小火煮12分鐘。"})[text])});
  const source = detail({ingredients:[{name:"BEEF",measure:"300 g"}, {name:"Courgettes",measure:"1/2 cup"}]});
  const snapshot = plain(source);
  const result = await h.api.localizeDetail(source, "52772");
  assert.equal(result.name_zh, "家常燉牛肉");
  assert.equal(result.instructions_zh, "小火煮12分鐘。");
  assert.deepEqual(plain(result.ingredients_zh), [{name:"牛肉",measure:"300 公克"}, {name:"櫛瓜",measure:"1/2 杯"}]);
  for (const name of ["id", "url", "instructions", "ingredients"]) assert.deepEqual(plain(result[name]), snapshot[name]);
  assert.deepEqual(source, snapshot);
  assert.deepEqual(h.calls.map(call => call.body.texts), [["Courgettes", "Simmer for 12 minutes."]]);
});

test("known measures change units while preserving every quantity", async () => {
  const h = harness();
  const measure = "1 1/2 TBSP + 0.25 cups, 300 g + 2 kg; to taste";
  const result = await h.api.localizeDetail(detail({instructions:"",ingredients:[{name:"Beef",measure}]}), "52772");
  assert.equal(result.ingredients_zh[0].measure, "1 1/2 大匙 + 0.25 杯, 300 公克 + 2 公斤; to taste");
  assert.equal(result.ingredients[0].measure, measure);
  assert.equal(h.calls.length, 0);
});

test("only public recipe fields reach the same-origin batch endpoint", async () => {
  const h = harness({words:{}});
  const secret = "PRIVATE_FIXTURE";
  await h.api.localizeDetail(detail({query:secret, api_key:secret, history:[secret]}), "52772");
  assert.equal(h.calls.length, 1);
  const [call] = h.calls;
  assert.equal(call.url, "/api/recipe-translate");
  assert.equal(call.options.method, "POST");
  assert.deepEqual(call.body, {texts:["Beef stew", "Beef", "Simmer for 12 minutes."]});
  assert(!call.options.body.includes(secret));
});

test("a translation survives reload and can be used offline", async () => {
  const data = new Map();
  const source = search("Public herb casserole");
  const first = await harness({data}).api.localizeSearch(source);
  assert(data.has(STORE));
  const offline = harness({data, service:() => {throw new Error("offline");}});
  assert.deepEqual(plain(await offline.api.localizeSearch(source)), plain(first));
  assert.equal(offline.calls.length, 0);
});

test("expired cache entries do not hide an unavailable translation", async () => {
  const text = "Public casserole";
  const data = new Map([[STORE, JSON.stringify([{text, zh:"舊譯文", at:NOW - 31*86400000}])]]);
  const h = harness({data, service:() => {throw new Error("offline");}});
  const result = await h.api.localizeSearch(search(text));
  assert.equal(result.results[0].name, text);
  assert.equal(result.results[0].name_zh, undefined);
  assert.equal(result.language, "original");
  assert.equal(h.calls.length, 1);
});

test("failed batches preserve originals and briefly suppress repeated requests", async () => {
  let unavailable = true;
  const h = harness({service:texts => {
    if (unavailable) throw new Error("offline");
    return translated(texts);
  }});
  assert.equal((await h.api.localizeSearch(search("Public stew"))).language, "original");
  await h.api.localizeSearch(search("Public porridge"));
  assert.equal(h.calls.length, 1);
  unavailable = false;
  h.advance(16000);
  assert.equal((await h.api.localizeSearch(search("Public stew"))).results[0].name_zh, "譯文 Public stew");
  assert.equal(h.calls.length, 2);
});

test("identical requests share the same batch while translation is in flight", async () => {
  let finish;
  const h = harness({service:texts => new Promise(resolve => {finish = () => resolve(translated(texts));})});
  const first = h.api.localizeSearch(search("Public dish"));
  const second = h.api.localizeSearch(search("Public dish"));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.calls.length, 1);
  finish();
  const results = await Promise.all([first, second]);
  assert(results.every(result => result.results[0].name_zh === "譯文 Public dish"));
});

test("dropping a numeric token keeps the original instructions", async () => {
  const h = harness({service:() => ["烤12分鐘。"]});
  const source = detail({instructions:"Bake 1 loaf for 12 minutes."});
  const result = await h.api.localizeDetail(source, "52772");
  assert.equal(result.instructions_zh, source.instructions);
  assert.equal(result.language, "partial");
});

test("extra or reordered numbers are rejected in both cached and new translations", async () => {
  const text = "Bake at 180 degrees for 15 minutes.";
  const data = new Map([[STORE, JSON.stringify([{text, zh:"烤180度15分鐘，再烤20分鐘。",at:NOW}])]]);
  const h = harness({data, service:() => ["先烤15分鐘，再升到180度。"]});
  const result = await h.api.localizeDetail(detail({instructions:text}), "52772");
  assert.equal(h.calls.length, 1);
  assert.equal(result.instructions_zh, text);
  assert.equal(result.language, "partial");
});

test("temperature scales and duration units are kept", async () => {
  const source = detail({instructions:"Bake at 350°F for 20 minutes."});
  for (const wrong of ["以350°C烤20分鐘。", "以350°F烤20小時。"]) {
    assert.equal((await harness({service:() => [wrong]}).api.localizeDetail(source, "52772")).instructions_zh, source.instructions);
  }
  const right = harness({service:() => ["以350°F烤20分鐘。"]});
  assert.equal((await right.api.localizeDetail(source, "52772")).instructions_zh, "以350°F烤20分鐘。");
});

test("long text is split into bounded fragments and keeps every step number", async () => {
  const h = harness();
  const instructions = Array.from({length:20}, (_, i) => "Step " + (i+1) + " slowly stir everything until evenly mixed.").join(" ");
  const result = await h.api.localizeDetail(detail({instructions}), "52772");
  const fragments = h.calls.flatMap(call => call.body.texts);
  assert(fragments.length > 1 && fragments.every(part => Buffer.byteLength(part) <= 480));
  assert.deepEqual(result.instructions_zh.match(/\d+/g), instructions.match(/\d+/g));
  assert.equal(result.language, "zh-Hant");
});

test("UTF-8 byte limits account for accented text and emoji", async () => {
  const h = harness();
  const instructions = "Réchauffer le bouillon 🍲 et mélanger. ".repeat(20);
  await h.api.localizeDetail(detail({instructions}), "52772");
  const fragments = h.calls.flatMap(call => call.body.texts);
  assert(fragments.length > 1 && fragments.every(part => Buffer.byteLength(part) <= 480));
});

test("one oversized token stays intact without a request", async () => {
  const h = harness();
  const instructions = "a".repeat(510);
  assert.equal((await h.api.localizeDetail(detail({instructions}), "52772")).instructions_zh, instructions);
  assert.equal(h.calls.length, 0);
});

test("storage failures do not discard the current translation", async () => {
  const h = harness();
  h.storage.getItem = h.storage.setItem = () => {throw new Error("blocked storage");};
  assert.equal((await h.api.localizeSearch(search("Public dish"))).results[0].name_zh, "譯文 Public dish");
});

test("already translated text and a provided Chinese title are reused", async () => {
  const h = harness({words:{}});
  const source = detail({name_zh:"家常燉牛肉", ingredients:[{name:"牛肉",measure:"300 克"}], instructions:"小火煮12分鐘。"});
  const result = await h.api.localizeDetail(source, "52772");
  assert.equal(result.name_zh, "家常燉牛肉");
  assert.equal(result.instructions_zh, source.instructions);
  assert.equal(h.calls.length, 0);
});

test("each transport batch has a bounded number of fragments", async () => {
  const h = harness({words:{}});
  const source = {...search("Dish 1"), results:Array.from({length:33}, (_, index) => ({id:String(index+1),name:"Dish " + (index+1)}))};
  const result = await h.api.localizeSearch(source);
  assert.deepEqual(h.calls.map(call => call.body.texts.length), [32,1]);
  assert.equal(result.results.length, 33);
  assert.equal(result.language, "zh-Hant");
});

test("invalid recipe IDs and unrelated sources make no translation requests", async () => {
  const h = harness();
  const privateResults = {...search("Private dish"), source:"私房菜"};
  const original = detail();
  assert.equal(await h.api.localizeSearch(privateResults), privateResults);
  assert.equal(await h.api.localizeDetail(original, "bad-id"), original);
  assert.equal(h.calls.length, 0);
});
