"use strict";

const $ = selector => document.querySelector(selector);
const safe = value => String(value ?? "").replace(/[&<>"']/g,
  mark => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[mark]);
const formatAmount = item => safe(item.quantity) + " " + safe(item.unit);
const options = () => ({
  servings: Number($("#servings").value), max_buy: Number($("#max-buy").value),
  excludes: $("#excludes").value, focus: $("#focus").value,
  ...(acceptedDinnerOptions?.recipe_source ? {recipe_source:acceptedDinnerOptions.recipe_source} : {})
});
$("#expired-banner").addEventListener("click", event => {
  const button = event.target.closest("#archive-expired");
  if (!button || !pantryState) return;
  void whileBusy(button, async () => {
    const items = pantryState.lots.filter(lot => lot.days !== null && lot.days < 0)
      .map(lot => ({lot_id:lot.id, expected_revision:lot.revision}));
    const result = await call("/api/stock/delete-expired", {items, action_id:crypto.randomUUID()});
    await refreshAfterMutation("已將 " + result.items.length + " 批過期食材移至紀錄；可從最近的庫存紀錄或日曆逐筆復原。");
  });
});
let lastPlan;
let acceptedDinnerOptions;
let conversationId;
let plannerMessages = [];
let recommendedRecipeIds = [];
const conversationStorageKey = "fridge.dinner-conversation.v1";
const dinnerHistoryKey = "fridge.dinner-history.v1";
function dinnerArchives() { try { return JSON.parse(localStorage.getItem(dinnerHistoryKey) || "{}"); } catch (_) { return {}; } }
function refreshDinnerHistory() {
  const picker = $("#dinner-history"); if (!picker) return;
  picker.innerHTML = '<option value="">選擇舊對話</option>' + Object.values(dinnerArchives()).filter(x => x.id !== conversationId && x.messages?.length).sort((a,b) => b.updated-a.updated).map(x => '<option value="'+safe(x.id)+'">'+safe((x.messages.find(m=>m.role==="user")?.text || "晚餐對話").slice(0,32))+ ' · '+safe(new Date(x.updated).toLocaleString())+'</option>').join('');
}
let activePublicRecipe;
let activeReceiptMeal;
let discoveredRecipes = [];
let toastTimer;
let planGeneration = 0;
let discoveryGeneration = 0;
let manualDiscovery = false;
let pantryState;
let pantryGeneration = 0;
let stapleSettingsDirty = false;
let shoppingImageUrl;
let dialogGeneration = 0;
let receiptUploadGeneration = 0;
let pendingReceiptPreview;
let calendarMonth = "";
let calendarDay = "";
let calendarGeneration = 0;
const recordStorageKey = "fridge.calendar-conversation.v1";
let recordConversationId;
let recordContext;
let recordMessages = [];
let plannerBusy = false;
let plannerClassifying = false;
let plannerComposing = false;
let stockChangedDuringPlan = false;
const pendingReceiptPlans = [];
const viewHeadings = {fridge:"hero-title", inventory:"inventory-title", recipes:"recipes-title", weather:"weather-title", calendar:"calendar-title"};
const filterIds = ["stock-search", "stock-location", "stock-status", "stock-sort"];

function publicRecipeUrl(value) {
  if (typeof value !== "string") return "";
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) && url.hostname && !url.username && !url.password ? url.href : "";
  } catch (_) { return ""; }
}

function validRecipeId(value) {
  return /^\d{1,10}$/.test(String(value || ""));
}

function clearDiscovery() {
  discoveredRecipes = [];
  $("#discover-results").replaceChildren();
}

async function resolvePublicRecipes(found, query) {
  const result = typeof RecipeBrowser !== "undefined" ? await RecipeBrowser.search(found, query) : found;
  if (typeof RecipeLocale === "undefined") return result;
  try { return await RecipeLocale.localizeSearch(result); }
  catch (_) { return {...result, language:"original"}; }
}

function prepareRecipeLocale() {
  if (typeof RecipeLocale === "undefined" || typeof RecipeLocale.prepare !== "function") return;
  try {
    const preparation = RecipeLocale.prepare();
    if (preparation && typeof preparation.catch === "function") preparation.catch(() => {});
  } catch (_) { /* Original recipe text remains available. */ }
}

function syncSearchIngredient(name) {
  if (!name || manualDiscovery) return;
  $("#external-ingredient").value = name;
}

async function call(path, body) {
  const controller = new AbortController();
  const slow = ["/api/receipt", "/api/receipt/plan", "/api/receipt/meal", "/api/agent/recipes",
    "/api/discover", "/api/details", "/api/public-recipe/plan", "/api/plan", "/api/ask", "/api/shopping",
    "/api/calendar/ask"].includes(path);
  const timeout = setTimeout(() => controller.abort(), slow ? 125000 : 30000);
  try {
    const init = {signal: controller.signal};
    if (body !== undefined) Object.assign(init, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
    });
    const response = await fetch(path, init);
    const type = response.headers.get("Content-Type") || "";
    if (response.ok && type.startsWith("image/png")) return await response.blob();
    if (!type.includes("application/json")) throw new Error("網站暫時無法完成這次操作，請重試。");
    const result = await response.json();
    if (response.status === 404 && path === "/api/public-recipe/plan") {
      throw new Error("目前的網頁後端還沒載入食譜試算。請重新啟動冰箱開飯網頁，再回來試算。");
    }
    if (response.status === 404 && path === "/api/family-recipes" && body !== undefined) {
      throw new Error("目前的網頁後端還沒載入新增食譜。請重新啟動冰箱開飯網頁後重試。");
    }
    if (!response.ok) throw responseError(result, "這次操作未完成。");
    return result;
  } catch (error) {
    if (controller.signal.aborted) throw new Error("等待回應逾時，請重新試一次。");
    if (error.name === "TypeError" || error.name === "SyntaxError") {
      throw new Error("暫時無法取得網站回應，請檢查連線後重試。");
    }
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}

async function requestConversation(path, input) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 125000);
  const body = {...input, conversation_id:conversationId};
  let reader;
  try {
    const response = await fetch("/api/ask/stream", {method:"POST", signal:controller.signal,
      headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
    if (response.status === 404) return await call(path, input);
    const type = response.headers.get("Content-Type") || "";
    if (type.includes("application/json")) {
      const result = await response.json();
      if (!response.ok) throw responseError(result, "這次對話未能完成。");
      return result;
    }
    if (!response.ok || !type.includes("application/x-ndjson") || !response.body) {
      throw new Error("晚餐助理暫時無法開始回覆。");
    }
    reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    while (true) {
      const {done, value} = await reader.read();
      pending += decoder.decode(value, {stream:!done});
      const lines = pending.split("\n");
      pending = lines.pop();
      if (done && pending.trim()) lines.push(pending);
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.type === "text" && typeof event.text === "string") showStreamText(event.text);
        if (event.type === "done" && event.result) return event.result;
        if (event.type === "error") throw responseError(event, "晚餐助理暫時無法回覆。");
      }
      if (done) throw new Error("回覆中途斷線，請再傳送一次。");
    }
  } catch (error) {
    if (controller.signal.aborted) throw new Error("等待回覆逾時，請再傳送一次。");
    if (error.name === "TypeError" || error.name === "SyntaxError") {
      throw new Error("回覆中途斷線，請再傳送一次。");
    }
    throw error;
  } finally {
    clearTimeout(timer);
    if (reader) await reader.cancel().catch(() => {});
  }
}

function notify(message) {
  const node = $("#toast");
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 6000);
}

async function whileBusy(button, task, onError) {
  const generation = dialogGeneration;
  if (button) button.disabled = true;
  try {
    await task();
  } catch (error) {
    if (onError) { onError(error); return; }
    notify(error.message);
    const dialogError = $("#dialog-error");
    if (generation === dialogGeneration && dialogError && $("#dialog").open) {
      dialogError.textContent = error.message;
      dialogError.hidden = false;
    }
  } finally {
    if (button) button.disabled = false;
  }
}

function lockForm(form) {
  const enabled = [...form.querySelectorAll("input, select, button")].filter(field => !field.disabled);
  for (const field of enabled) field.disabled = true;
  return () => { for (const field of enabled) field.disabled = false; };
}

function badge(lot) {
  if (lot.days === null) return '<span class="status unknown">未填日期</span>';
  if (lot.days < 0) return '<span class="status expired">已過日期</span>';
  if (lot.days <= 3) return '<span class="status urgent">' + (lot.days === 0 ? "今天" : lot.days + " 天內") + '</span>';
  return '<span class="status">有庫存</span>';
}

function readFilters() {
  return Object.fromEntries(filterIds.map(id => [id, $("#" + id).value]));
}

function saveFilters() {
  try { localStorage.setItem("fridge-stock-filters", JSON.stringify(readFilters())); } catch (_) { /* Private browsing can disable storage. */ }
}

function loadFilters() {
  try {
    const saved = JSON.parse(localStorage.getItem("fridge-stock-filters") || "{}");
    for (const id of filterIds) {
      if (typeof saved[id] === "string") $("#" + id).value = saved[id];
    }
    if (!$("#stock-sort").value) $("#stock-sort").value = "expiry";
  } catch (_) { /* Defaults remain usable. */ }
}

function renderStock() {
  if (!pantryState) return;
  const expired = pantryState.lots.filter(lot => lot.days !== null && lot.days < 0);
  const expiredBanner = $("#expired-banner");
  expiredBanner.hidden = !expired.length;
  expiredBanner.innerHTML = expired.length
    ? '<span>有 ' + expired.length + ' 批食材已過標示日期</span>'
      + '<button id="archive-expired" class="secondary" type="button">一鍵移至過期紀錄</button>'
    : "";
  const restock = (pantryState.staples || []).filter(item => item.needed > 0);
  const restockBanner = $("#restock-banner");
  restockBanner.hidden = !restock.length;
  restockBanner.innerHTML = restock.length
    ? '<div><strong>常備食材需要補貨</strong><p>' + restock.map(item =>
      safe(item.name) + ' 還差 ' + formatAmount({quantity:item.needed, unit:item.unit})).join("、")
      + '</p></div><button id="restock-staples" class="secondary" type="button">帶入入庫表單</button>'
    : "";
  const filters = readFilters();
  const search = filters["stock-search"].trim().toLocaleLowerCase();
  const location = filters["stock-location"];
  const status = filters["stock-status"];
  const rows = pantryState.lots.filter(lot =>
    (!search || lot.name.toLocaleLowerCase().includes(search)) && (!location || lot.location === location) &&
    (!status || (status === "active" && (lot.days === null || lot.days >= 0)) ||
      (status === "soon" && lot.days !== null && lot.days >= 0 && lot.days <= 3) ||
      (status === "expired" && lot.days !== null && lot.days < 0) ||
      (status === "unknown" && lot.days === null)));
  const expiryOrder = (a, b) => (a.days ?? Infinity) - (b.days ?? Infinity) || a.id - b.id;
  const locations = filters["stock-sort"] === "chilled" ? ["冷藏", "冷凍", "常溫"] : ["冷凍", "冷藏", "常溫"];
  rows.sort((a, b) => {
    switch (filters["stock-sort"]) {
      case "frozen": case "chilled": return locations.indexOf(a.location) - locations.indexOf(b.location) || expiryOrder(a, b);
      case "name": return a.name.localeCompare(b.name, "zh-Hant") || expiryOrder(a, b);
      case "newest": return b.id - a.id;
      default: return expiryOrder(a, b);
    }
  });
  const count = [search, location, status].filter(Boolean).length;
  $("#filter-count").textContent = count ? count + " 項篩選" : "";
  $("#stock-count").textContent = "顯示 " + rows.length + " / " + pantryState.lots.length + " 批食材";
  $("#stock").innerHTML = rows.map(lot =>
    '<div class="stock-row"><div><strong>' + safe(lot.name) + '</strong><small>' +
    safe(lot.location) + (lot.expiry ? ' · ' + safe(lot.expiry) : '') +
    '</small></div><span class="qty">' + formatAmount(lot) + '</span>' + badge(lot)
    + '<details class="stock-more"><summary aria-label="管理' + safe(lot.name) + '庫存" title="編輯或移除">⋯</summary>'
    + '<div class="stock-menu"><button type="button" data-edit-lot="' + lot.id + '">編輯食材</button>'
    + '<button class="remove-stock" type="button" data-delete-lot="' + lot.id + '">移出庫存</button></div></details></div>'
  ).join("") || '<p class="empty">' + (pantryState.lots.length ? '沒有符合篩選的食材，可試著清除篩選。' : '登記食材或匯入收據，就能開始規劃。') + '</p>';
}

function renderStapleSettings() {
  if (!pantryState || stapleSettingsDirty) return;
  const rows = $("#staple-rows");
  rows.innerHTML = (pantryState.staples || []).map(stapleRow).join("");
}

function stapleRow(staple) {
  return '<div class="staple-row"><label>食材<span class="staple-name" data-staple-name>'
    + safe(staple.name) + '</span></label>'
    + '<label>最低庫存量<input data-staple-quantity type="number" min=".001" step=".001" value="'
    + safe(staple.quantity) + '" required></label><span class="staple-unit">' + safe(staple.unit) + '</span></div>';
}

function showStapleRestock() {
  const items = (pantryState?.staples || []).filter(item => item.needed > 0);
  if (!items.length) return;
  showPreview({
    source:"常備食材補貨", preview_id:crypto.randomUUID(),
    rows:items.map(item => ({name:item.name, quantity:item.needed, unit:item.unit, expiry:"", location:"冷藏"})),
  });
}

function eventAction(event) {
  if (event.undone) return "";
  if (event.kind === "cook") return ' <button class="text-button" data-undo="' + safe(event.id) + '" type="button">撤銷烹煮</button>';
  if (["edit", "delete"].includes(event.kind)) return ' <button class="text-button" data-restore="' + safe(event.id) + '" type="button">復原' + (event.kind === "delete" ? '移除' : '修改') + '</button>';
  if (event.kind === "add" && event.detail.can_undo_import) {
    return ' <button class="text-button" data-undo-import="' + safe(event.id) + '" type="button">撤銷整批匯入</button>';
  }
  return "";
}

function eventTime(value, onlyTime = false) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("zh-TW", {timeZone: "Asia/Taipei", ...(onlyTime
    ? {hour:"2-digit", minute:"2-digit", hour12:false}
    : {month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false})}).format(date);
}

async function refresh(defaults = false) {
  const generation = ++pantryGeneration;
  const state = await call("/api/state");
  if (generation !== pantryGeneration) return;
  pantryState = state;
  renderStapleSettings();
  $("#pantry-load-error").hidden = true;
  $("#mode").textContent = state.demo ? "示範食材" : "我的冰箱";
  $("#sample").hidden = !state.demo || !["fridge", "inventory"].includes(currentView());
  $("#date").textContent = state.today;
  $("#available-count").textContent = new Set(state.lots.filter(lot => lot.days === null || lot.days >= 0).map(lot => lot.name)).size;
  $("#urgent-count").textContent = state.lots.filter(lot => lot.days !== null && lot.days >= 0 && lot.days <= 3).length;
  const focus = $("#focus");
  const selectedFocus = focus.value;
  const focusNames = new Set([...state.ingredients, ...state.lots.map(lot => lot.name), selectedFocus]);
  focusNames.delete("");
  focus.replaceChildren(new Option("不限", ""), ...Array.from(focusNames, name => new Option(name, name)));
  focus.value = selectedFocus;
  const external = $("#external-ingredient");
  const selectedExternal = external.value;
  if (selectedExternal) focusNames.add(selectedExternal);
  $("#recipe-ingredient-hints").replaceChildren(...Array.from(focusNames, name => new Option(name, name)));
  renderStock();
  $("#journal").innerHTML = state.history.length ? '<ul>' + state.history.map(event =>
    '<li>' + safe(event.detail.title) + '<br><small class="meta">' + safe(eventTime(event.time)) +
    (event.undone ? " · 已撤銷" : "") + '</small>' +
    eventAction(event) + '</li>'
  ).join("") + '</ul>' : '<p class="empty">確認入庫或煮完後會出現在這裡。</p>';
  if (defaults && !acceptedDinnerOptions && !$("#excludes").value) {
    $("#excludes").value = state.excludes.join("、");
  }
  if (!calendarMonth) {
    calendarDay = state.today;
    calendarMonth = state.today.slice(0, 7);
  }
  await loadCalendar();
}

async function loadPantry(button) {
  await whileBusy(button, () => refresh(!pantryState), error => {
    $("#pantry-load-error").hidden = false;
    notify(error.message);
  });
}

async function refreshAfterMutation(message, generation) {
  if (generation === dialogGeneration) closeDialog();
  try {
    await refresh();
    notify(message);
  } catch (_) {
    $("#pantry-load-error").hidden = false;
    notify(message + " 庫存畫面暫時無法重新整理。");
  }
  await refreshStockPlan();
}

function closeStockMenus() {
  document.querySelectorAll(".stock-more[open]").forEach(menu => { menu.open = false; });
}

function showLotEdit(lot) {
  closeStockMenus();
  const units = ["g", "kg", "mL", "L", "顆"];
  const places = ["冷凍", "冷藏", "常溫"];
  const select = (name, items, selected) => '<select name="' + name + '">' + items.map(value =>
    '<option value="' + safe(value) + '"' + (value === selected ? ' selected' : '') + '>' + safe(value) + '</option>').join("") + '</select>';
  dialog("編輯「" + lot.name + "」", '<p class="meta">只修改這一批食材。存放位置與日期也可以一起調整。</p>'
    + '<form id="lot-edit-form" class="lot-edit-form">'
    + '<label class="full-field">食材名稱<input name="name" value="' + safe(lot.name) + '" maxlength="35" required></label>'
    + '<label>剩餘數量<input name="quantity" type="number" min=".001" step=".001" value="' + safe(lot.quantity) + '" required></label>'
    + '<label>單位' + select("unit", units, lot.unit) + '</label>'
    + '<label>標示日期<input name="expiry" type="date" value="' + safe(lot.expiry) + '"></label>'
    + '<label>存放位置' + select("location", places, lot.location) + '</label>'
    + '<div class="dialog-actions"><button class="primary" type="submit">儲存修改</button></div></form>');
  const generation = dialogGeneration;
  const actionId = crypto.randomUUID();
  $("#lot-edit-form").addEventListener("submit", event => {
    event.preventDefault();
    if (event.submitter?.disabled) return;
    const row = Object.fromEntries(new FormData(event.currentTarget));
    const unlock = lockForm(event.currentTarget);
    void whileBusy(null, async () => {
      const result = await call("/api/stock/edit", {lot_id:lot.id, row, expected_revision:lot.revision ?? 0, action_id:actionId});
      await refreshAfterMutation((result.title || "已更新這批食材") + "。可在最近紀錄復原。", generation);
    }).finally(unlock);
  });
}

function showLotRemoval(lot) {
  closeStockMenus();
  dialog("移出「" + lot.name + "」？", '<p>這一批 ' + formatAmount(lot) + ' 會從目前庫存移除。</p>'
    + '<p class="meta">操作會留下紀錄，可從「最近的庫存紀錄」或日曆復原。</p>'
    + '<div class="dialog-actions"><button id="confirm-stock-delete" class="primary danger-button" type="button">確認移出庫存</button></div>');
  const generation = dialogGeneration;
  const actionId = crypto.randomUUID();
  $("#confirm-stock-delete").addEventListener("click", event => whileBusy(event.currentTarget, async () => {
    const result = await call("/api/stock/delete", {lot_id:lot.id, expected_revision:lot.revision ?? 0, action_id:actionId});
    $("#journal").closest("details").open = true;
    await refreshAfterMutation((result.title || "已移出庫存") + "。可按紀錄旁的「復原移除」。", generation);
  }));
}

function handleHistoryAction(event) {
  const button = event.target.closest("[data-undo], [data-restore], [data-undo-import]");
  if (!button) return;
  const mode = button.dataset.undo ? "cook" : button.dataset.undoImport ? "import" : "stock";
  const eventId = button.dataset.undo || button.dataset.undoImport || button.dataset.restore;
  const [title, explanation, path, done] = {
    cook: ["撤銷烹煮紀錄", "這筆烹煮所使用的份量會回到原本的批次。", "/api/undo", "已還原原批次的食材用量。"],
    import: ["撤銷整批匯入", "這次匯入的所有批次將一起撤銷。", "/api/stock/undo-import", "已撤銷整批匯入。"],
    stock: ["復原庫存調整", "將復原這筆修改或移除。", "/api/stock/restore", "已復原庫存調整。"]
  }[mode];
  dialog(title, '<p>' + explanation + '若相關批次已有後續變更，系統會提示你核對。</p>'
    + '<div class="dialog-actions"><button class="primary" type="button" id="confirm-undo">確認' + (mode === "stock" ? '復原' : '撤銷') + '</button></div>');
  const generation = dialogGeneration;
  const actionId = crypto.randomUUID();
  $("#confirm-undo").addEventListener("click", click => whileBusy(click.currentTarget, async () => {
    await call(path, {event_id:eventId, action_id:actionId});
    await refreshAfterMutation(done, generation);
  }));
}

async function loadCalendar() {
  if ($("#calendar").hidden || !calendarMonth || !calendarDay) return;
  const generation = ++calendarGeneration;
  const grid = $("#calendar-grid");
  const requestMonth = calendarMonth, requestDay = calendarDay;
  grid.setAttribute("aria-busy", "true");
  try {
    const calendar = await call("/api/calendar?month=" + encodeURIComponent(requestMonth) + "&day=" + encodeURIComponent(requestDay));
    if (generation !== calendarGeneration) return;
    const [year, month] = calendarMonth.split("-").map(Number);
    $("#calendar-month").textContent = year + " 年 " + month + " 月";
    $("#calendar-day-title").textContent = calendarDay.replaceAll("-", " / ") + " 的廚房";
    const summaries = new Map((calendar.days || []).map(day => [day.date, day]));
    const count = new Date(Date.UTC(year, month, 0)).getUTCDate();
    const offset = new Date(Date.UTC(year, month - 1, 1)).getUTCDay();
    let html = '<span class="calendar-blank" aria-hidden="true"></span>'.repeat(offset);
    for (let day = 1; day <= count; day++) {
      const date = calendarMonth + "-" + String(day).padStart(2, "0");
      const entry = summaries.get(date) || {};
      const add = Number(entry.add_count || 0), cook = Number(entry.cook_count || 0);
      const change = Number(entry.edit_count || 0) + Number(entry.delete_count || 0) + Number(entry.undo_count || 0);
      const dinner = Number(entry.dinner_count || 0), expiry = Number(entry.expiry_count || 0);
      const title = year + "年" + month + "月" + day + "日" + (add ? "，入庫 " + add + " 筆" : "")
        + (cook ? "，烹煮 " + cook + " 筆" : "") + (change ? "，庫存整理 " + change + " 筆" : "")
        + (dinner ? "，已安排晚餐" : "") + (expiry ? "，" + expiry + " 批食材標示到期" : "");
      html += '<button type="button" class="calendar-day' + (date === pantryState?.today ? ' is-today' : '')
        + (date === calendarDay ? ' is-selected' : '') + '" data-calendar-date="' + date
        + '" tabindex="' + (date === calendarDay ? 0 : -1) + '" aria-label="' + safe(title)
        + '"' + (date === pantryState?.today ? ' aria-current="date"' : '')
        + ' aria-pressed="' + (date === calendarDay) + '"><span>' + day + '</span><span class="day-dots" aria-hidden="true">'
        + (add ? '<span class="legend-dot add-dot"></span>' : '') + (cook ? '<span class="legend-dot cook-dot"></span>' : '')
        + (change ? '<span class="legend-dot change-dot"></span>' : '')
        + (dinner ? '<span class="legend-dot dinner-dot"></span>' : '')
        + (expiry ? '<span class="legend-dot expiry-dot"></span>' : '') + '</span></button>';
    }
    const activeDay = document.activeElement?.dataset?.calendarDate;
    grid.innerHTML = html;
    if (activeDay) {
      const nextFocus = grid.querySelector('[data-calendar-date="' + (activeDay.startsWith(requestMonth) ? activeDay : requestDay) + '"]');
      grid.querySelector('[tabindex="0"]')?.setAttribute("tabindex", "-1");
      nextFocus?.setAttribute("tabindex", "0");
      nextFocus?.focus({preventScroll:true});
    }
    const labels = {add:"食材入庫", cook:"下廚料理", edit:"修改食材", delete:"移出庫存", undo:"撤銷烹煮", restore:"復原庫存", undo_import:"撤銷整批匯入"};
    $("#calendar-events").innerHTML = calendar.events?.length ? calendar.events.map(event => {
      const items = event.detail.items || [];
      const description = items.map(item => safe(item.name) + (item.quantity !== undefined ? ' ' + formatAmount(item) : '')).join("、");
      const style = event.kind === "cook" ? "event-cook" : event.kind === "add" ? "" : "event-change";
      return '<article class="activity-event' + (event.undone ? ' event-undone' : '') + '" data-record-id="' + safe(event.id)
        + '" tabindex="-1"><div class="event-heading"><span class="event-kind '
        + style + '">' + safe(labels[event.kind] || "庫存整理") + '</span><strong>' + safe(event.detail.title)
        + '</strong><time>' + safe(eventTime(event.time, true)) + '</time></div>'
        + (description ? '<p>' + description + '</p>' : '') + (event.undone ? '<p>這筆操作已撤銷／復原</p>' : '')
        + eventAction(event) + '</article>';
    }).join("") : '<p class="empty">這一天還沒有廚房紀錄。入庫、煮完或整理庫存後，都會記在這裡。</p>';
    renderCalendarPlan(calendar, requestDay);
  } catch (error) {
    if (generation !== calendarGeneration) return;
    $("#calendar-day-title").textContent = requestDay.replaceAll("-", " / ") + " 的廚房";
    $("#calendar-dinner").replaceChildren();
    $("#calendar-expiry").replaceChildren();
    $("#calendar-events").innerHTML = '<p class="inline-error">暫時無法讀取日曆紀錄。</p>'
      + '<button id="retry-calendar" class="secondary" type="button">重新載入日曆</button>';
    $("#retry-calendar").addEventListener("click", event => whileBusy(event.currentTarget, loadCalendar));
  } finally {
    if (generation === calendarGeneration) grid.removeAttribute("aria-busy");
  }
}

function renderCalendarPlan(calendar, day) {
  const dinner = $("#calendar-dinner"), expiry = $("#calendar-expiry");
  const chosen = calendar.planned_dinner;
  const recipes = calendar.dinner_recipes || [];
  const editable = day >= pantryState?.today && recipes.length > 0;
  dinner.innerHTML = (chosen ? '<p><strong>晚餐安排</strong> ' + safe(chosen.name) + '</p>' : "")
    + (editable ? '<button id="edit-calendar-dinner" class="secondary" type="button">'
      + (chosen ? '調整晚餐安排' : '安排晚餐') + '</button>' : "");
  const expiring = calendar.expiring_lots || [];
  expiry.innerHTML = expiring.length ? '<h4>這天的食材效期</h4><ul class="ingredient-list">'
    + expiring.map(lot => '<li><span>' + safe(lot.name) + ' · ' + safe(lot.location)
      + '</span><span>' + formatAmount(lot) + '</span></li>').join("") + '</ul>' : "";
  if (!editable) return;
  $("#edit-calendar-dinner").addEventListener("click", () => {
    const generation = dialog("安排 " + day + " 的晚餐", '<form id="calendar-dinner-form">'
      + '<label>家庭食譜<select id="calendar-dinner-choice"><option value="">尚未安排</option>'
      + recipes.map(recipe => '<option value="' + safe(recipe.id) + '"'
        + (recipe.id === chosen?.recipe_id ? ' selected' : '') + '>' + safe(recipe.name) + '</option>').join("")
      + '</select></label><div class="dialog-actions"><button class="primary" type="submit">儲存安排</button></div></form>');
    $("#calendar-dinner-form").addEventListener("submit", event => {
      event.preventDefault();
      const recipe_id = $("#calendar-dinner-choice").value;
      const unlock = lockForm(event.currentTarget);
      void whileBusy(null, async () => {
        await call("/api/calendar/dinner", {day, recipe_id});
        if (generation === dialogGeneration) closeDialog();
        if (!$("#calendar").hidden && calendarMonth === day.slice(0, 7)) await loadCalendar();
        notify(recipe_id ? "已儲存晚餐安排。" : "已清除這天的晚餐安排。");
      }).finally(unlock);
    });
  });
}

function moveCalendarMonth(offset) {
  if (!calendarMonth) return;
  const [year, month] = calendarMonth.split("-").map(Number);
  const next = new Date(Date.UTC(year, month - 1 + offset, 1));
  calendarMonth = next.toISOString().slice(0, 7);
  calendarDay = calendarMonth + "-01";
  return loadCalendar();
}

function setNavigationMenu(open, focusToggle = false) {
  const toggle = $("#nav-toggle");
  $("#primary-nav").hidden = !open;
  toggle.setAttribute("aria-expanded", String(open));
  if (focusToggle) toggle.focus({preventScroll:true});
}

function syncNavigation(focusHeading = false) {
  const selected = currentView();
  for (const name of Object.keys(viewHeadings)) {
    $("#" + name).hidden = selected !== name;
    const link = $("#nav-" + name);
    if (selected === name) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  for (const link of document.querySelectorAll("#view-tabs a")) {
    if (link.getAttribute("href") === "#" + selected) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  $("#sample").hidden = !["fridge", "inventory"].includes(selected) || !pantryState?.demo;
  if (!$("#primary-nav").hidden) setNavigationMenu(false);
  if (focusHeading) {
    if ($("#dialog").open) closeDialog();
    else dialogGeneration++;
    closeStockMenus();
    window.scrollTo(0, 0);
    $("#" + viewHeadings[selected]).focus({preventScroll:true});
    if (selected === "fridge" && activePublicRecipe) scrollPlannerConversation(true);
  }
  if (selected === "calendar") void loadCalendar();
  else ++calendarGeneration;
}

function currentView() {
  const name = window.location.hash.slice(1);
  return Object.hasOwn(viewHeadings, name) ? name : "fridge";
}

function openView(name) {
  if (currentView() === name) return;
  window.location.hash = "#" + name;
}

function setDinnerFields(current, updateDiscovery = false) {
  $("#servings").value = current.servings;
  $("#max-buy").value = current.max_buy;
  $("#excludes").value = current.excludes.join("、");
  if (current.focus && ![...$("#focus").options].some(option => option.value === current.focus)) {
    $("#focus").add(new Option(current.focus, current.focus));
  }
  $("#focus").value = current.focus;
  if (updateDiscovery) syncSearchIngredient(current.focus);
}

function renderExecution(result = {}, earlier = [], prefix = "trace") {
  const report = [...earlier, result.execution].filter(entry => Array.isArray(entry?.calls));
  const calls = report.flatMap(entry => entry.calls);
  const steps = Array.isArray(result.trace) ? result.trace : [];
  const overview = $("#" + prefix + "-overview");
  const stepList = $("#" + prefix + "-steps");
  const callList = $("#" + prefix + "-calls");
  const elapsed = report.reduce((total, entry) => total + (Number(entry.elapsed_ms) || 0), 0);
  overview.textContent = calls.length
    ? "共 " + calls.length + " 筆呼叫 · " + (elapsed / 1000).toFixed(2) + " 秒"
    : steps.length ? "本次步驟" : "完成一次晚餐試算後，這裡會顯示工具與結果。";
  stepList.innerHTML = steps.map(step => "<li>" + safe(step) + "</li>").join("");
  stepList.hidden = !steps.length;
  const details = value => '<pre>' + safe(JSON.stringify(value ?? {}, null, 2)) + '</pre>';
  callList.innerHTML = calls.map(call => '<li><details><summary><code>' + safe(call.tool) + '</code><span>'
    + (call.status === "error" ? "失敗 · " : "") + safe(Number(call.elapsed_ms).toFixed(1)) + ' ms</span></summary>'
    + '<h4>參數</h4>' + details(call.arguments) + '<h4>結果</h4>' + details(call.result) + '</details></li>').join("");
  callList.hidden = !calls.length;
}

function renderRecordMessages() {
  $("#record-chat-messages").innerHTML = recordMessages.map(entry => {
    const user = entry.role === "user";
    const links = (entry.references || []).filter(ref => /^\d{4}-\d{2}-\d{2}$/.test(ref.date)
      && ["event", "expiry", "dinner"].includes(ref.target)
      && (ref.target !== "event" || /^[a-zA-Z0-9-]{1,64}$/.test(ref.event_id)));
    return '<article class="chat-message ' + (user ? 'chat-user' : 'chat-assistant') + (entry.error ? ' chat-error' : '')
      + '"><div class="chat-bubble"><span class="chat-name">' + (user ? "你" : "廚房紀錄助理")
      + '</span><p class="chat-text">' + safe(entry.text) + '</p>'
      + links.map(ref => '<button type="button" class="text-button" data-record-date="' + ref.date
        + '" data-record-target="' + ref.target + '" data-record-event="' + safe(ref.event_id) + '">查看 '
        + ref.date.replaceAll("-", "/") + ' 的紀錄</button>').join("") + '</div></article>';
  }).join("");
  const feed = $("#record-chat-feed");
  feed.scrollTop = feed.scrollHeight;
}

function restoreRecordConversation() {
  recordConversationId = crypto.randomUUID();
  try {
    const saved = JSON.parse(sessionStorage.getItem(recordStorageKey) || "null");
    if (!saved || !/^[a-zA-Z0-9-]{12,64}$/.test(saved.id || "")) return;
    recordConversationId = saved.id;
    recordContext = saved.previous;
    recordMessages = Array.isArray(saved.messages) ? saved.messages.slice(-30).filter(entry => entry
      && typeof entry.text === "string" && ["assistant", "user"].includes(entry.role)
      && (!entry.references || Array.isArray(entry.references))) : [];
    renderRecordMessages();
    if (saved.execution?.calls?.length) {
      renderExecution({execution:saved.execution}, [], "record-trace");
      $("#record-trace").hidden = false;
    }
  } catch (_) { /* Browser storage is optional for the live conversation. */ }
}

async function sendRecordQuestion(event) {
  event.preventDefault();
  const input = $("#record-question");
  const button = $("#record-send");
  const message = input.value.trim();
  if (!message || button.disabled) return;
  const history = recordMessages.filter(entry => !entry.error).slice(-30).map(({role, text}) => ({role, text}));
  button.disabled = true;
  $("#record-chat-status").hidden = false;
  $("#record-trace").hidden = true;
  const user = {role:"user", text:message};
  recordMessages.push(user);
  renderRecordMessages();
  try {
    const result = await call("/api/calendar/ask", {message, day:calendarDay, history, previous:recordContext,
      conversation_id:recordConversationId});
    recordContext = result.context || recordContext;
    recordMessages.push({role:"assistant", text:result.answer, references:result.references});
    renderExecution(result, [], "record-trace");
    $("#record-trace").hidden = !result.execution?.calls?.length;
    if (input.value.trim() === message) input.value = "";
    try {
      sessionStorage.setItem(recordStorageKey, JSON.stringify({id:recordConversationId, previous:recordContext,
        messages:recordMessages.slice(-30), execution:result.execution}));
    } catch (_) { /* The result stays available until this page closes. */ }
  } catch (error) {
    user.error = true;
    recordMessages.push({role:"assistant", text:error.message, error:true});
    if (error.execution?.calls?.length) {
      renderExecution(error, [], "record-trace");
      $("#record-trace").hidden = false;
    }
  } finally {
    button.disabled = false;
    $("#record-chat-status").hidden = true;
    renderRecordMessages();
    if (!$("#calendar").hidden) input.focus({preventScroll:true});
  }
}

function responseError(result, fallback) {
  const error = new Error(result.error || fallback);
  if (result.execution) error.execution = result.execution;
  return error;
}

function renderPlan(plan, updateFields, updateDiscovery = true) {
  activePublicRecipe = undefined;
  activeReceiptMeal = undefined;
  const previousSeen = acceptedDinnerOptions?.focus === plan.options.focus ? recommendedRecipeIds : [];
  const shown = [...(plan.matched || []).map(menu => "private:" + menu.id),
    ...(plan.public_suggestions || []).map(recipe => "public:" + recipe.id)];
  if (!(plan.matched || []).length && plan.closest && plan.options.recipe_source !== "public") shown.push("private:" + plan.closest.id);
  const seen = [...new Set([...previousSeen, ...(plan.options.recommended_ids || []), ...shown])].slice(-1000);
  recommendedRecipeIds = seen;
  if (plan.options.recommended_ids) {
    plan.options = {...plan.options};
    delete plan.options.recommended_ids;
  }
  lastPlan = plan;
  acceptedDinnerOptions = plan.options;
  saveConversation();
  $("#planner-options").hidden = false;
  const current = plan.options;
  if (plan.decision) {
    if (updateFields) setDinnerFields(current, false);
    $("#plans").innerHTML = '<div class="chat-actions"><button type="button" class="secondary" data-dinner-choice="public">'+(plan.decision === "missing" ? "仍想找這個食材的公開食譜" : "改看公開食譜")+'</button><button type="button" class="secondary" data-dinner-choice="stock">依現有食材做私房食譜</button></div>';
    renderExecution(plan); return;
  }
  if (updateFields) setDinnerFields(current, updateDiscovery);
  const closest = plan.closest;
  const menuCard = (menu, closest = false, alternativeFocus = "") => {
    const missing = menu.missing.map(item => safe(item.name) + " " + formatAmount(item)).join("、");
    const used = (menu.stock_used || []).map(item => safe(item.name) + " " + formatAmount(item)).join("、");
    const urgent = menu.urgent.map(safe).join("、");
    return '<article class="dish"><div><strong>' + safe(menu.name) + '</strong>' +
      (missing ? '<span class="status buy">補買 ' + menu.missing.length + ' 種</span>'
               : '<span class="status">庫存足夠</span>') +
      '<p>約 ' + menu.minutes + ' 分鐘</p>' +
      (urgent ? '<span class="status urgent">⚡ 優先消耗即期：' + urgent + '</span>' : '') +
      (used ? '<p>會用庫存 ' + used + '</p>' : '') +
      (menu.family_note ? '<p class="family-note">' + safe(menu.family_note) + '</p>' : '') +
      (missing ? '<p>還缺 ' + missing + '</p>' : '') +
      (menu.source ? '<p class="dish-source">' + safe(menu.source) + '</p>' : '') +
      '</div><button class="secondary" type="button" '
      + (alternativeFocus ? 'data-alternative-focus="' + safe(alternativeFocus) + '">改用 ' + safe(alternativeFocus)
        : 'data-dish="' + safe(menu.id) + '">' + (closest ? '查看缺料' : '查看做法'))
      + '</button></article>';
  };
  const publicResults = (plan.public_suggestions || []).slice(0, 3);
  const publicCards = publicResults.length ? '<section class="alternatives"><h3>' + (current.recipe_source === "public" ? "公開食譜" : "也可參考這些網路食譜") + '</h3>'
    + '<p class="meta">公開食譜未標示原始人數時，以下為原食譜用量，尚未依指定人數換算；杯、匙等單位也可能需人工核對。</p>'
    + publicResults.map(recipe => {
      const missing = recipe.report.rows.filter(row => row.status === "missing");
      const status = recipe.over_limit ? "超過補買上限" : recipe.check_count ? "計量單位需核對" : missing.length
        ? "需準備 " + recipe.missing_count + " 種" : "原份量庫存足夠";
      return '<article class="dish"><div><strong>' + safe(localizedRecipeName(recipe)) + '</strong>'
        + '<span class="status' + (recipe.check_count || missing.length ? ' buy' : '') + '">' + safe(status) + '</span>'
        + (recipe.stock_used.length ? '<p>可用庫存 ' + recipe.stock_used.map(safe).join("、") + '</p>' : '')
        + (missing.length ? '<p>還需準備 ' + missing.map(row => safe((row.name_zh || row.name) + " " + missingRecipeAmount(row))).join("、") + '</p>' : '')
        + (recipe.translation_partial ? '<p class="meta">部分翻譯未完成，保留原文。</p>' : '')
        + '<p class="dish-source">TheMealDB' + (recipe.cached ? ' · 先前查詢結果' : '') + '</p></div>'
        + '<button class="secondary" type="button" data-public-dish="' + safe(recipe.id) + '">查看公開做法</button></article>';
    }).join("") + '</section>' : "";
  let rows = plan.matched.map(menu => menuCard(menu)).join("");
  if (!rows && current.recipe_source === "public") {
    rows = publicCards || (plan.more_recipes && plan.public_search_note) ? "" : '<p class="plan-note">' + safe(plan.public_search_note || "目前沒有符合條件的公開食譜。") + '</p>';
  } else if (!rows && plan.more_recipes && publicCards) {
    rows = "";
  } else if (!rows) {
    rows = closest
      ? '<p class="plan-note">依目前份數，還需要補齊下列食材。這道菜超過你設定的補買上限，尚不能直接製作。</p>' + menuCard(closest, true)
      : '<p class="' + (publicCards ? 'plan-note' : 'inline-error') + '">' + safe(plan.message || '目前條件還無法組成一道料理。請核對指定食材是否也被排除，以及庫存名稱、數量和單位。') + '</p>';
  }
  if (publicResults.some(recipe => !recipe.missing_count && !recipe.check_count)) rows = publicCards + rows;
  else rows += publicCards;
  const alternatives = (plan.alternatives || []).slice(0, 3);
  if (alternatives.length) {
    const seasonings = new Set(["醬油", "食用油", "青蔥", "蒜頭", "鹽", "胡椒", "糖"]);
    rows += '<section class="alternatives"><h3>也可以改用其他食材</h3>'
      + '<p class="meta">以下保留份數、忌口與補買上限。按「改用」會更換指定食材，重新規劃。</p>'
      + alternatives.map(menu => {
        const primary = menu.needed.find(item => !seasonings.has(item.name)) || menu.needed[0];
        return primary ? menuCard(menu, false, primary.name) : "";
      }).join("") + '</section>';
  }
  if (plan.public_search_note && (current.recipe_source !== "public" || publicCards)) rows += '<p class="plan-note">' + safe(plan.public_search_note) + '</p>';
  if (plan.discovery && !publicCards) {
    rows += '<p class="plan-note">想看看其他做法？<a href="#recipes">前往食譜查詢</a></p>';
  }
  $("#plans").innerHTML = '<p class="meta plan-conditions">本次條件 ' + safe(plannerConditions(current)) + '</p>' + rows;
  renderExecution(plan);
  if (plan.discovery && updateDiscovery && !manualDiscovery) {
    const generation = ++discoveryGeneration;
    syncSearchIngredient(current.focus);
    if (!plan.discovery.live && !plan.discovery.cached && plan.discovery.browser_fallback) {
      clearDiscovery();
      $("#discover-results").textContent = "正在讀取食譜…";
    }
    resolvePublicRecipes(plan.discovery, plan.discovery.query || current.focus).then(found => {
      if (generation === discoveryGeneration) renderDiscovery(found, true);
    }).catch(() => {
      if (generation === discoveryGeneration) renderDiscovery(plan.discovery, true);
    });
  }
}

async function replan(values = acceptedDinnerOptions, path = "/api/plan", updateFields = false) {
  // Refresh an existing conversation after stock changes, but wait for a
  // request before offering the first dinner suggestions.
  if (!values) return;
  const generation = ++planGeneration;
  const previousDiscovery = discoveryGeneration;
  const plan = path === "/api/ask" ? await requestConversation(path, values) : await call(path, values);
  if (generation !== planGeneration) return;
  renderPlan(plan, path === "/api/ask" || updateFields,
    !manualDiscovery && previousDiscovery === discoveryGeneration);
  return plan;
}

async function refreshStockPlan() {
  if (plannerBusy) {
    stockChangedDuringPlan = true;
    return;
  }
  try {
    if (activePublicRecipe) await refreshPublicRecipePlan();
    else if (activeReceiptMeal) await replanReceiptMeal({...activeReceiptMeal, refresh:true});
    else await replan();
  }
  catch (error) {
    if (activeReceiptMeal && !activePublicRecipe && !plannerBusy) {
      $("#plans").innerHTML = '<p class="inline-error">' + safe(error.message) + '</p>';
      renderExecution(error);
    }
    notify("庫存已更新。晚餐建議暫時無法重算：" + error.message);
  }
}

function scrollPlannerConversation(showReply = false) {
  const feed = $("#planner-chat-feed");
  if (!feed) return;
  const reply = $("#planner-messages")?.lastElementChild;
  if (showReply && reply?.getBoundingClientRect && feed.getBoundingClientRect) {
    feed.scrollTop += reply.getBoundingClientRect().top - feed.getBoundingClientRect().top - 12;
  } else {
    feed.scrollTop = feed.scrollHeight;
  }
}

function displayPlannerMessage({role, text, error}) {
  const log = $("#planner-messages");
  if (!log) return;
  const user = role === "user";
  const html = '<article class="chat-message ' + (user ? 'chat-user' : 'chat-assistant')
    + (error ? ' chat-error' : '') + '"><div class="chat-bubble"><span class="chat-name">'
    + (user ? '你' : '晚餐小幫手') + '</span><p class="chat-text">' + safe(text) + '</p></div></article>';
  if (log.insertAdjacentHTML) log.insertAdjacentHTML('beforeend', html); else log.innerHTML += html;
}

function saveConversation() {
  try {
    const snapshot = {id:conversationId, messages:plannerMessages.slice(-100), options:acceptedDinnerOptions, recipe:activePublicRecipe?.recipe, receiptMeal:activeReceiptMeal, plan:lastPlan, recommendedIds:recommendedRecipeIds, updated:Date.now()};
    sessionStorage.setItem(conversationStorageKey, JSON.stringify(snapshot));
    if (snapshot.messages.length) {
      const archives = dinnerArchives(); archives[conversationId] = snapshot;
      localStorage.setItem(dinnerHistoryKey, JSON.stringify(archives));
    }
    refreshDinnerHistory();
  } catch (_) { /* The live conversation still works without browser storage. */ }
}

function resetDinnerConversation({clearInput = true} = {}) {
  saveConversation();
  ++planGeneration;
  conversationId = crypto.randomUUID();
  plannerMessages = [];
  recommendedRecipeIds = [];
  acceptedDinnerOptions = undefined;
  lastPlan = undefined;
  activePublicRecipe = undefined;
  activeReceiptMeal = undefined;
  $("#planner-messages").innerHTML = '<article class="chat-message chat-assistant"><div class="chat-bubble"><span class="chat-name">晚餐小幫手</span><p class="chat-text">今天想吃什麼？告訴我想用的食材。</p></div></article>';
  $("#plans").innerHTML = "";
  $("#planner-options").hidden = false;
  setDinnerFields({servings:1,max_buy:1,focus:"",excludes:pantryState?.excludes || []});
  if (clearInput) $("#ask").value = "";
  renderExecution();
  saveConversation();
  scrollPlannerConversation();
}

function restoreConversation() {
  conversationId = crypto.randomUUID();
  try {
    const saved = JSON.parse(sessionStorage.getItem(conversationStorageKey) || "null");
    refreshDinnerHistory();
    if (!saved || !/^[a-zA-Z0-9-]{12,64}$/.test(saved.id || "")) return;
    conversationId = saved.id;
    recommendedRecipeIds = Array.isArray(saved.recommendedIds) ? saved.recommendedIds : (saved.options?.recommended_ids || []);
    plannerMessages = Array.isArray(saved.messages) ? saved.messages.slice(-100).filter(entry =>
      entry && (entry.role === "user" || entry.role === "assistant") && typeof entry.text === "string") : [];
    $("#planner-messages").innerHTML = "";
    plannerMessages.forEach(displayPlannerMessage);
    if (saved.options && Array.isArray(saved.options.excludes)) {
      acceptedDinnerOptions = saved.options;
      setDinnerFields(acceptedDinnerOptions);
    }
    if (saved.recipe && validRecipeId(saved.recipe.id) && Array.isArray(saved.recipe.ingredients)) {
      activePublicRecipe = {recipe:saved.recipe};
      renderPublicRecipePlan({name:saved.recipe.name, rows:[]});
    } else if (saved.receiptMeal && /^[a-zA-Z0-9-]{12,64}$/.test(saved.receiptMeal.event_id || "")
      && saved.receiptMeal.options && Array.isArray(saved.receiptMeal.options.excludes)) {
      activeReceiptMeal = saved.receiptMeal;
    }
    if (saved.plan && !saved.recipe && !saved.receiptMeal) renderPlan(saved.plan, true, false);
    refreshDinnerHistory();
    scrollPlannerConversation();
  } catch (_) { /* Start with an empty conversation if storage is unavailable. */ }
}

function conversationHistory() {
  return plannerMessages.filter(entry => entry.committed && !entry.error).slice(-32)
    .map(({role, text}) => ({role, text:text.slice(0, 1600)}));
}

function appendPlannerMessage(role, text, error = false, committed = !error) {
  const entry = {role, text, error, committed};
  plannerMessages.push(entry);
  displayPlannerMessage(entry);
  saveConversation();
  scrollPlannerConversation();
  return entry;
}

function showStreamText(text) {
  const bubble = $("#planner-stream-reply");
  const output = $("#planner-stream-text");
  bubble.hidden = false;
  $("#planner-chat-status").hidden = true;
  output.textContent += text;
  scrollPlannerConversation();
}

function clearStreamText() {
  $("#planner-stream-reply").hidden = true;
  $("#planner-stream-text").textContent = "";
}

function plannerConditions(settings) {
  return settings.servings + ' 人份，最多補買 ' + settings.max_buy + ' 種'
    + (settings.focus ? '，想用' + settings.focus : '')
    + (settings.excludes?.length ? '，不吃' + settings.excludes.join('、') : '')
    + (settings.recipe_source === 'private' ? '，僅私房食譜' : settings.recipe_source === 'public' ? '，僅公開食譜' : '');
}

function plannerReply(plan) {
  if (plan.decision) return plan.message;
  if (plan.more_recipes) {
    const count = (plan.matched || []).length + (plan.public_suggestions || []).length;
    if (count) return '保留原本的條件，這次找到 ' + count + ' 道尚未推薦過的料理。可點下方菜卡查看做法。';
    return plan.public_search_note || '目前沒有其他符合原條件且尚未推薦的料理。可以調整補買上限或更換食材。';
  }
  const response = plan.assistant_reply || plan.advisor_note;
  const displayReply = typeof response === "string" && response.trim();
  const lines = [];
  // Use either the Agent's explanation or the deterministic fallback, not both.
  // For explicit source requests, render verified cards/results only so history cannot leak other sources.
  if (displayReply && !plan.options.recipe_source) return response.trim().replace(/\*\*([^*]+)\*\*/g, "$1");
  lines.push('好，這次安排 ' + plannerConditions(plan.options) + '。');
  const publicOptions = plan.public_suggestions || [];
  if (plan.options.recipe_source === "public") {
    if (!publicOptions.length) lines.push(plan.public_search_note || "目前沒有符合條件的公開食譜。");
  } else if (plan.matched.length) {
    const best = plan.matched[0];
    const used = (best.stock_used || []).map(item => item.name + ' ' + item.quantity + ' ' + item.unit).join('、');
    if (used) lines.push('「' + best.name + '」會用到庫存的 ' + used + '。' + (best.missing.length ? '缺料已列在菜卡。' : '目前庫存足夠。'));
    else lines.push('找到 ' + plan.matched.length + ' 道符合條件的菜，像是'
      + plan.matched.slice(0, 3).map(menu => '「' + menu.name + '」').join('、') + '。');
  } else if (plan.closest) {
    const missing = plan.closest.missing.map(item => item.name + ' ' + item.quantity + ' ' + item.unit).join('、');
    lines.push('最接近的是「' + plan.closest.name + '」，但還需要補齊' + missing + '，超過目前的補買上限。');
    lines.push('你可以接著調整人數、換食材，或告訴我能補買幾種。');
  } else {
    lines.push(plan.message || '目前條件還無法組成一道料理。可以換個食材，或調整份數與忌口，我再幫你看看。');
  }
  if (publicOptions.length) {
    const first = publicOptions[0];
    lines.push('公開食譜「' + localizedRecipeName(first) + '」' + (first.stock_used.length ? '可用庫存 ' + first.stock_used.join('、') : '可參考原食譜') + '。'
      + (first.over_limit ? '仍需準備 ' + first.missing_count + ' 種，超過你這次的補買上限。' : ''));
  } else if (plan.public_search_note && plan.options.recipe_source !== "public") {
    lines.push(plan.public_search_note);
  }
  if (plan.matched.length || publicOptions.length) lines.push('可點下方菜卡查看份量、缺料和做法。');
  return lines.join('\n');
}

function setPlannerBusy(busy) {
  plannerBusy = busy;
  clearStreamText();
  if (busy) renderExecution();
  const send = $("#send-ask");
  const apply = $("#plan-form button[type=submit]");
  if (send) send.disabled = busy;
  if (apply) apply.disabled = busy;
  if ($("#new-dinner-chat")) $("#new-dinner-chat").disabled = busy || plannerClassifying;
  const status = $("#planner-chat-status");
  if (status) status.hidden = !busy;
  $("#planner-chat-feed")?.setAttribute?.('aria-busy', String(busy));
  $("#plans").hidden = busy;
  if (!busy && pendingReceiptPlans.length) {
    const planReceipt = pendingReceiptPlans.shift();
    stockChangedDuringPlan = false;
    void planReceipt();
  } else if (!busy && stockChangedDuringPlan) {
    stockChangedDuringPlan = false;
    void refreshStockPlan();
  }
}

function isMoreRecipeRequest(text) {
  return /還有(?:沒有|其他|別的|更多|嗎|呢|什麼)|(?:有沒有|有無)(?:其他|別的|更多).*?(?:料理|菜|食譜)|再(?:幫我)?(?:推薦|找|給我|提供)|看看其他|這些(?:我)?都不喜歡|換(?:一批|其他料理)/.test(text);
}

async function sendPlannerRequest(text, values, path, rawInput) {
  if (plannerBusy || plannerClassifying || !text.trim()) return;
  const body = path === "/api/ask" ? {...values, history:conversationHistory()} : values;
  if (path === "/api/ask" && isMoreRecipeRequest(text) && body.previous) body.previous = {...body.previous, recommended_ids:recommendedRecipeIds};
  setPlannerBusy(true);
  const entry = appendPlannerMessage('user', text, false, false);
  if (rawInput !== undefined && $("#ask").value === rawInput) $("#ask").value = "";
  try {
    const plan = await replan(body, path, true);
    if (!plan) {
      appendPlannerMessage('assistant', '冰箱資料剛有更新，以下以最新的晚餐建議為準。');
      return;
    }
    entry.committed = true;
    appendPlannerMessage('assistant', plannerReply(plan));
    if (rawInput !== undefined && $("#ask").value === rawInput) $("#ask").value = '';
  } catch (error) {
    if (error.execution) renderExecution(error);
    if (rawInput !== undefined && !$("#ask").value) $("#ask").value = rawInput;
    appendPlannerMessage('assistant', '這次沒有完成規劃：' + error.message
      + (rawInput !== undefined ? '\n你的訊息還在輸入框，可以再按一次傳送。' : '\n可以再套用一次條件，或用下方訊息告訴我。'), true);
  } finally {
    setPlannerBusy(false);
    scrollPlannerConversation(true);
    if (currentView() === "fridge") $("#ask")?.focus?.({preventScroll:true});
  }
}

function dialog(title, html) {
  const generation = ++dialogGeneration;
  if (shoppingImageUrl) {
    URL.revokeObjectURL(shoppingImageUrl);
    shoppingImageUrl = undefined;
  }
  $("#dialog-title").textContent = title;
  $("#dialog-body").innerHTML = html + '<p id="dialog-error" class="inline-error" hidden></p>';
  if (!$("#dialog").open) $("#dialog").showModal();
  return generation;
}

function closeDialog() {
  dialogGeneration++;
  if (shoppingImageUrl) URL.revokeObjectURL(shoppingImageUrl);
  shoppingImageUrl = undefined;
  if ($("#dialog").open) $("#dialog").close();
}

function renderReceiptMeal(result) {
  const meal = result.meal;
  activePublicRecipe = undefined;
  lastPlan = undefined;
  acceptedDinnerOptions = result.options;
  activeReceiptMeal = {event_id:result.event_id, options:result.options,
    pair:meal ? [meal.main.id, meal.side.id] : undefined};
  setDinnerFields(result.options);
  saveConversation();
  $("#planner-options").hidden = false;
  renderExecution(result);
  const dish = (label, recipe) => '<details class="receipt-meal-dish"><summary>' + label + ' · ' + safe(recipe.name)
    + '</summary><p class="meta">約 ' + safe(recipe.minutes) + ' 分鐘 · ' + safe(recipe.source)
    + '</p><ul class="ingredient-list">' + recipe.needed.map(item => '<li><span>' + safe(item.name) + '</span><span>'
      + formatAmount(item) + '</span></li>').join("") + '</ul><h4>做法</h4><ol>'
    + recipe.steps.map(step => '<li>' + safe(step) + '</li>').join("") + '</ol></details>';
  const missing = !meal ? "" : meal.missing.map(row => {
    const needed = meal.needed.find(item => item.name === row.name && item.unit === row.unit);
    return '<li><span>' + safe(row.name) + ' <small class="meta">共需 ' + formatAmount(needed)
      + '</small></span><strong>還缺 ' + formatAmount(row) + '</strong></li>';
  }).join("");
  $("#plans").innerHTML = '<section class="public-recipe-estimate receipt-meal"><h3>這張收據的晚餐搭配</h3>'
    + '<p class="meta">' + safe(plannerConditions(result.options)) + '</p>'
    + (meal ? dish("主食", meal.main) + dish("配菜", meal.side)
      + '<h4>整餐採買清單</h4>'
      + (meal.over_limit ? '<p class="plan-note">這是最接近的搭配，仍超出設定的補買上限。</p>' : '')
      + (missing ? '<ul class="ingredient-list">' + missing + '</ul>' : '<p class="meta">庫存足夠，整餐不用補買。</p>')
      + (meal.receipt_used.length ? '<p class="meta">用到這次入庫的 ' + meal.receipt_used.map(safe).join('、') + '。</p>' : '')
      : '<p class="plan-note">目前庫存與條件沒有合適的主食和配菜組合。可調整晚餐條件後再試。</p>')
    + '<button type="button" class="text-button" data-recheck-receipt-meal>依目前條件重算整餐</button></section>';
}

async function replanReceiptMeal(body) {
  const generation = ++planGeneration;
  const result = await call("/api/receipt/meal", body);
  if (generation !== planGeneration) return;
  renderReceiptMeal(result);
  return result;
}

function finishReceipt(result, showFeedback, wholeMeal = false) {
  const earlier = [result.previewExecution, result.execution];
  const generation = showFeedback ? dialog("食材已入庫", '<p class="meta">' + safe(result.title) + '</p>'
    + '<p id="receipt-plan-feedback" role="status"></p>'
    + '<div class="dialog-actions"><button id="retry-receipt-plan" class="primary" type="button" hidden>重新規劃晚餐</button></div>') : -1;
  const feedback = showFeedback ? $("#receipt-plan-feedback") : null;
  const retry = showFeedback ? $("#retry-receipt-plan") : null;
  if (!showFeedback) notify(result.title + "。");
  const stockRefresh = refresh().catch(() => { $("#pantry-load-error").hidden = false; });
  async function makePlan() {
    if (retry) retry.hidden = true;
    if (plannerBusy) {
      pendingReceiptPlans.push(makePlan);
      if (feedback) feedback.textContent = "上一個晚餐需求完成後，會接著用新庫存規劃。";
      return;
    }
    if (feedback) feedback.textContent = "正在用更新後的庫存規劃晚餐…";
    setPlannerBusy(true);
    try {
      await stockRefresh;
      if (wholeMeal) {
        const plan = await replanReceiptMeal({event_id:result.id, options:acceptedDinnerOptions || options()});
        if (!plan) throw new Error("晚餐條件已有更新，請再試一次。");
        renderExecution(plan, earlier);
        const meal = plan.meal;
        const missing = meal?.missing.map(row => row.name + ' ' + row.quantity + ' ' + row.unit).join('、');
        appendPlannerMessage('assistant', meal
          ? '已用入庫後的食材安排整餐。主食是「' + meal.main.name + '」，配菜是「' + meal.side.name + '」。'
            + (missing ? '兩道合計還缺 ' + missing + '。' : '整餐庫存足夠，不用補買。')
          : '食材已入庫。目前庫存與條件沒有合適的主食和配菜組合，可調整條件後再試。');
      } else if (activePublicRecipe) {
        const report = await refreshPublicRecipePlan();
        if (!report) throw new Error("目前討論的食譜已有更新，請再試一次。");
        renderExecution(report, earlier);
        appendPlannerMessage('assistant', '已依入庫後的食材重算。\n' + publicRecipeSummary(report));
      } else {
        const plan = await replan({event_id: result.id, options: acceptedDinnerOptions || options()}, "/api/receipt/plan", true);
        if (!plan) throw new Error("晚餐條件已有更新，請再試一次。");
        renderExecution(plan, earlier);
        appendPlannerMessage('assistant', '已用入庫後的食材規劃晚餐。\n' + plannerReply(plan));
      }
      if (generation === dialogGeneration) {
        closeDialog();
        openView("fridge");
        $("#planner-chat-feed")?.scrollIntoView?.({block:"nearest"});
      }
      notify(result.title + "。晚餐建議已更新。");
    } catch (error) {
      renderExecution(error, earlier);
      if (feedback) feedback.textContent = "食材已入庫。晚餐規劃未完成。「重新規劃晚餐」會沿用這次入庫紀錄。";
      if (retry) retry.hidden = false;
      if (generation === dialogGeneration) {
        $("#dialog-error").textContent = error.message;
        $("#dialog-error").hidden = false;
      }
      notify("食材已入庫。" + error.message);
    } finally {
      setPlannerBusy(false);
      scrollPlannerConversation(true);
    }
  }
  retry?.addEventListener("click", () => {
    if (generation !== dialogGeneration) return;
    $("#dialog-error").hidden = true;
    void makePlan();
  });
  void makePlan();
}

function showPreview(preview, photoUrl = "", sample = false) {
  const receiptFlow = preview.receipt_flow === true;
  const canPlanMeal = Boolean(preview.fingerprint);
  const units = ["g", "kg", "mL", "L", "顆"];
  const places = ["冷藏", "冷凍", "常溫"];
  const select = (field, list, value) => '<select required data-field="' + field + '">'
    + (value ? '' : '<option value="" selected disabled>請選擇</option>') + list.map(item =>
    '<option' + (item === value ? ' selected' : '') + '>' + safe(item) + '</option>').join("") + '</select>';
  function editRow(row) {
    const unitChoices = row.unit && !units.includes(row.unit) ? [row.unit, ...units] : units;
    const observed = receiptFlow && typeof row.observed_measure === "string" ? row.observed_measure.trim() : "";
    return '<div class="edit-row"><label>食材<input data-field="name" required maxlength="35" value="' + safe(row.name) + '"></label>'
      + '<label>數量<input data-field="quantity" required min=".001" step=".001" type="number" value="'
      + safe(row.quantity) + '">'
      + (observed ? '<small class="meta">原文份量 ' + safe(observed) + '</small>' : '')
      + '</label><label>單位' + select("unit", unitChoices, row.unit || (receiptFlow ? "" : "g"))
      + '</label><label>有效日期<input data-field="expiry" type="date" value="' + safe(row.expiry)
      + '"></label><label>位置' + select("location", places, row.location || "冷藏") + '</label>'
      + (receiptFlow ? '<button type="button" class="text-button" data-remove-receipt-row>移除此項</button>' : '')
      + '</div>';
  }
  const emptyPhoto = receiptFlow && !preview.rows.length;
  const fields = (emptyPhoto ? [{}] : preview.rows).map(editRow).join("");
  const generation = dialog(preview.source,
    (sample ? '<p class="plan-note">這是預填明細的示範收據。可上傳自己的照片測試辨識。</p>' : '')
    + (photoUrl ? '<details class="receipt-original"><summary>查看原圖</summary>'
      + '<div id="receipt-photo-frame" class="receipt-photo-frame" tabindex="0" role="region" aria-label="收據原圖">'
      + '<img class="receipt-photo" src="' + safe(photoUrl) + '" alt="供核對的收據照片"></div>'
      + '<button id="receipt-photo-zoom" class="text-button" type="button" aria-pressed="false">放大原圖</button></details>' : '')
    + (emptyPhoto ? '<p class="plan-note">請依照片補登食材。</p>' : '')
    + '<p class="meta">' + (preview.source === "採買清單"
      ? '已將採買品項和數量帶入表單，請調整實際購入數量並填寫包裝標示的效期。'
      : '請核對食材、數量和單位。效期以包裝標示為準。')
      + '</p><form id="edit-form" class="dialog-form">'
    + fields + '<div class="dialog-actions">'
    + (receiptFlow ? '<button id="add-receipt-row" class="secondary" type="button">＋補登食材</button>' : '')
    + '<button class="primary" type="submit">'
    + (receiptFlow ? '確認入庫並規劃晚餐' : '確認入庫') + '</button>'
    + (canPlanMeal ? '<button id="plan-receipt-meal" class="secondary" type="submit" aria-describedby="receipt-meal-hint">'
      + '用這張收據排一餐</button>' : '') + '</div>'
    + (canPlanMeal ? '<p id="receipt-meal-hint" class="meta">排一餐會先確認入庫，再一起試算主食和配菜。</p>' : '')
    + '</form>');
  if (photoUrl) {
    $("#receipt-photo-zoom").addEventListener("click", event => {
      const button = event.currentTarget;
      const enlarged = $("#receipt-photo-frame").classList.toggle("is-zoomed");
      button.setAttribute("aria-pressed", String(enlarged));
      button.textContent = enlarged ? "縮回原圖" : "放大原圖";
    });
  }
  const form = $("#edit-form");
  const getRows = () => [...form.querySelectorAll(".edit-row")];
  let saving = false;
  if (receiptFlow) {
    const add = $("#add-receipt-row");
    const maxRows = 25;
    function updatePhotoControls(rows) {
      add.disabled = rows.length >= maxRows;
      for (const row of rows) row.querySelector("[data-remove-receipt-row]").disabled = rows.length <= 1;
    }
    add.addEventListener("click", () => {
      if (saving || add.disabled) return;
      add.parentElement.insertAdjacentHTML("beforebegin", editRow({}));
      const rows = getRows();
      updatePhotoControls(rows);
      rows.at(-1).querySelector('[data-field="name"]').focus();
    });
    form.addEventListener("click", event => {
      const remove = event.target.closest("[data-remove-receipt-row]");
      if (!remove || saving || remove.disabled) return;
      const row = remove.closest(".edit-row");
      const fallback = row.nextElementSibling?.matches(".edit-row") ? row.nextElementSibling : row.previousElementSibling;
      row.remove();
      updatePhotoControls(getRows());
      fallback?.querySelector('[data-field="name"]')?.focus();
    });
    updatePhotoControls(getRows());
  }
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (saving) return;
    const wholeMeal = canPlanMeal && event.submitter?.id === "plan-receipt-meal";
    saving = true;
    $("#dialog-error").hidden = true;
    const rows = getRows().map(row =>
      Object.fromEntries([...row.querySelectorAll("[data-field]")].map(field => [field.dataset.field, field.value])));
    const unlock = lockForm(form);
    void whileBusy(null, async () => {
      const result = await call("/api/add", {rows, fingerprint: preview.fingerprint, action_id: preview.preview_id});
      if (receiptFlow || wholeMeal) {
        finishReceipt({...result, previewExecution:preview.execution}, generation === dialogGeneration, wholeMeal);
        return;
      }
      await refreshAfterMutation(result.title + "。", generation);
    }).finally(() => { unlock(); saving = false; });
  });
}

function showDish(id) {
  const menu = [...lastPlan.matched, lastPlan.closest].find(row => row && row.id === id);
  if (!menu) return;
  const selection = lastPlan.options;
  const plannedAction = crypto.randomUUID();
  const itemList = menu.needed.map(item => {
    const miss = menu.missing.find(row => row.name === item.name);
    return '<li><span>' + safe(item.name) + '</span><span>' + formatAmount(item) +
      (miss ? ' <span class="status buy">缺 ' + formatAmount(miss) + '</span>' : '') + '</span></li>';
  }).join("");
  const lotList = menu.allocated.filter(row => row.expiry && menu.urgent.includes(row.name))
    .map(row => safe(row.name) + ' ' + formatAmount(row) + '（' + safe(row.expiry) + '）').join("、");
  const steps = menu.steps.map(step => "<li>" + safe(step) + "</li>").join("");
  const generation = dialog(menu.name, '<p class="meta">' + menu.servings + ' 人份 · 約 ' + menu.minutes + ' 分鐘 · ' + safe(menu.source)
    + '</p>' + (menu.family_note ? '<p class="family-note">' + safe(menu.family_note) + '</p>' : '')
    + (menu.note ? '<p class="plan-note">' + safe(menu.note) + '</p>' : '')
    + (menu.missing.length ? '<p class="plan-note">目前還有缺料，補齊並入庫後才能確認煮完。</p>' : '')
    + '<ul class="ingredient-list">' + itemList + '</ul>'
    + (lotList ? '<p class="meta">先用批次 ' + lotList + '</p>' : "")
    + '<h3>做法</h3><ol>' + steps + '</ol><div class="dialog-actions">'
    + (menu.missing.length ? '<button id="shopping" class="secondary" type="button">製作採買圖片</button>'
       : '<button id="cook" class="primary" type="button">確認煮完，扣庫存</button>') + '</div>');
  $("#shopping")?.insertAdjacentHTML?.("afterend", '<button id="shopping-to-stock" class="secondary" type="button">買回來了（一鍵入庫）</button>');
  const addShoppingRows = () => showPreview({
    source:"採買清單", preview_id:crypto.randomUUID(),
    rows:menu.missing.map(item => ({...item, expiry:"", location:"冷藏"})),
  });
  $("#shopping-to-stock")?.addEventListener("click", addShoppingRows);
  $("#cook")?.addEventListener("click", () => {
    const leftovers = menu.leftovers || [];
    const choices = leftovers.map(item => '<label class="remainder-choice">順便用完剩餘的 '
      + formatAmount(item) + ' ' + safe(item.name) + '（清零該批次）<input type="checkbox" data-use-remainder value="'
      + item.lot_id + '"></label>').join("");
    const confirmGeneration = dialog("確認煮完", (choices
      ? '<p>這道料理有少量剩餘食材，可選擇一併用完：</p><div class="dialog-form">' + choices + '</div>'
      : '<p>確認依食譜份量扣除庫存？</p>')
      + '<div class="dialog-actions"><button id="confirm-cook" class="primary" type="button">確認煮完，扣庫存</button></div>');
    $("#confirm-cook").addEventListener("click", event => whileBusy(event.currentTarget, async () => {
      const useRemainders = [...$("#dialog-body").querySelectorAll("[data-use-remainder]:checked")]
        .map(input => Number(input.value));
      const result = await call("/api/cook", {
        recipe_id:id, options:selection, action_id:plannedAction, use_remainders:useRemainders,
      });
      $("#journal").closest("details").open = true;
      const detail = result.leftover_used?.length ? " 已一併用完 " + result.leftover_used
        .map(item => item.name + " " + item.quantity + " " + item.unit).join("、") + "。" : "";
      await refreshAfterMutation(result.title + "。庫存已更新，可以到紀錄撤銷。" + detail, confirmGeneration);
    }));
  });
  $("#shopping")?.addEventListener("click", event => whileBusy(event.currentTarget, async () => {
    const blob = await call("/api/shopping", {recipe_id: id, options: selection});
    if (generation !== dialogGeneration) return;
    if (!(blob instanceof Blob) || !blob.type.startsWith("image/png")) throw new Error("採買圖片暫時無法製作，請重試。");
    const url = URL.createObjectURL(blob);
    const missing = menu.missing.map(item => '<li>' + safe(item.name) + ' ' + formatAmount(item) + '</li>').join("");
    dialog("今天的採買清單", '<p class="meta">已依「' + safe(menu.name) + '」的 ' + selection.servings
      + ' 人份計算，只列需要補買的食材。</p><ul id="shopping-text">' + missing + '</ul>'
      + '<details><summary>預覽採買圖片</summary><img class="shopping-preview" src="' + safe(url)
      + '" alt=""></details><div class="dialog-actions">'
      + '<button id="shopping-to-stock" class="secondary" type="button">我買回來了（一鍵入庫）</button>'
      + '<button id="copy-shopping" class="secondary" type="button">複製清單</button>'
      + '<a class="primary image-download" href="' + safe(url) + '" download="shopping-list.png">下載圖片</a></div>');
    shoppingImageUrl = url;
    $("#shopping-to-stock").addEventListener("click", () => showPreview({
      source:"採買清單", preview_id:crypto.randomUUID(),
      rows:menu.missing.map(item => ({...item, expiry:"", location:"冷藏"})),
    }));
    $("#copy-shopping").addEventListener("click", event => whileBusy(event.currentTarget, async () => {
      if (!navigator.clipboard?.writeText) throw new Error("瀏覽器無法使用剪貼簿，請選取上方清單文字複製。");
      await navigator.clipboard.writeText(menu.missing.map(item => item.name + " " + item.quantity + " " + item.unit).join("\n"));
      notify("已複製採買清單。");
    }));
  }));
}

$("#close-dialog").addEventListener("click", closeDialog);
$("#dialog").addEventListener("cancel", event => {
  event.preventDefault();
  closeDialog();
});
for (const id of filterIds) {
  $("#" + id).addEventListener(id === "stock-search" ? "input" : "change", () => { saveFilters(); renderStock(); });
}
$("#reset-filters").addEventListener("click", () => {
  for (const id of filterIds) $("#" + id).value = id === "stock-sort" ? "expiry" : "";
  saveFilters(); renderStock();
});
$("#staple-rows").addEventListener("input", event => {
  if (event.target.matches("[data-staple-quantity]")) stapleSettingsDirty = true;
});
$("#save-staples").addEventListener("click", event => whileBusy(event.currentTarget, async () => {
  const staples = [...$("#staple-rows").querySelectorAll(".staple-row")].map(row => ({
    name:row.querySelector("[data-staple-name]").textContent,
    quantity:row.querySelector("[data-staple-quantity]").value,
    unit:row.querySelector(".staple-unit").textContent,
  })).filter(item => item.quantity !== "");
  const result = await call("/api/staples", {staples});
  stapleSettingsDirty = false;
  await refresh();
  notify("已儲存常備食材補貨門檻。");
}));
$("#restock-banner").addEventListener("click", event => {
  if (event.target.closest("#restock-staples")) showStapleRestock();
});
$("#stock").addEventListener("click", event => {
  const button = event.target.closest("[data-edit-lot], [data-delete-lot]");
  if (!button) return;
  const lot = pantryState.lots.find(row => row.id === Number(button.dataset.editLot || button.dataset.deleteLot));
  if (!lot) return;
  if (button.dataset.editLot) showLotEdit(lot); else showLotRemoval(lot);
});
document.addEventListener("click", event => {
  if (!event.target.closest(".stock-more")) closeStockMenus();
  if (!$("#primary-nav").hidden && !event.target.closest("#nav-menu")) setNavigationMenu(false);
});
$("#stock").addEventListener("toggle", event => {
  if (!event.target.matches(".stock-more[open]")) return;
  document.querySelectorAll(".stock-more[open]").forEach(menu => { if (menu !== event.target) menu.open = false; });
  const stock = event.currentTarget;
  const actions = event.target.querySelector(".stock-menu");
  const clipped = actions.getBoundingClientRect().bottom - stock.getBoundingClientRect().bottom;
  if (clipped > 0) stock.scrollTop += clipped + 4;
}, true);
$("#stock").addEventListener("keydown", event => {
  if (event.key !== "Escape") return;
  const open = event.currentTarget.querySelector(".stock-more[open]");
  if (!open) return;
  open.open = false;
  if (open.contains(event.target)) open.querySelector("summary").focus({preventScroll:true});
  event.preventDefault();
});
$("#calendar-prev").addEventListener("click", event => whileBusy(event.currentTarget, () => moveCalendarMonth(-1)));
$("#calendar-next").addEventListener("click", event => whileBusy(event.currentTarget, () => moveCalendarMonth(1)));
$("#calendar-today").addEventListener("click", event => whileBusy(event.currentTarget, async () => {
  if (!pantryState) return;
  calendarDay = pantryState.today;
  calendarMonth = calendarDay.slice(0, 7);
  await loadCalendar();
}));
$("#calendar-grid").addEventListener("click", event => {
  const button = event.target.closest("[data-calendar-date]");
  if (!button || button.dataset.calendarDate.slice(0, 7) !== calendarMonth) return;
  calendarDay = button.dataset.calendarDate;
  void loadCalendar();
});
$("#calendar-grid").addEventListener("keydown", event => {
  const offset = {ArrowLeft:-1, ArrowRight:1, ArrowUp:-7, ArrowDown:7}[event.key];
  const current = event.target.closest("[data-calendar-date]");
  if (!offset || !current) return;
  event.preventDefault();
  const days = [...event.currentTarget.querySelectorAll("[data-calendar-date]")];
  const target = days[days.indexOf(current) + offset];
  if (!target) return;
  current.tabIndex = -1;
  target.tabIndex = 0;
  target.focus();
});
$("#calendar-events").addEventListener("click", handleHistoryAction);
$("#record-chat-form").addEventListener("submit", sendRecordQuestion);
$("#record-chat-messages").addEventListener("click", async event => {
  const button = event.target.closest("[data-record-date]");
  if (!button) return;
  const day = button.dataset.recordDate;
  const type = button.dataset.recordTarget;
  const id = button.dataset.recordEvent;
  calendarDay = day;
  calendarMonth = day.slice(0, 7);
  await loadCalendar();
  if ($("#calendar").hidden || calendarDay !== day) return;
  const selector = type === "event" && /^[a-zA-Z0-9-]{1,64}$/.test(id) ? '[data-record-id="' + id + '"]'
    : type === "expiry" ? "#calendar-expiry" : "#calendar-dinner";
  const target = $(selector) || $("#calendar-day-title");
  $(".record-highlight")?.classList?.remove("record-highlight");
  target.classList.add("record-highlight");
  target.setAttribute("tabindex", "-1");
  target.focus({preventScroll:true});
  target.scrollIntoView({block:"nearest"});
});
$("#focus").addEventListener("change", event => syncSearchIngredient(event.currentTarget.value));
$("#plan-form").addEventListener("submit", event => {
  event.preventDefault();
  const current = options();
  const values = {...current, excludes: current.excludes.split(/[、，,；;]/).map(value => value.trim()).filter(Boolean)};
  void sendPlannerRequest('晚餐條件：' + plannerConditions(values), values, '/api/plan');
});
$("#save-excludes").addEventListener("click", event => whileBusy(event.currentTarget, async () => {
  const status = $("#preference-status");
  status.textContent = "正在儲存…";
  const excludes = options().excludes.split(/[、，,；;]/).map(value => value.trim()).filter(Boolean);
  try {
    const result = await call("/api/preferences", {excludes});
    status.textContent = result.excludes.length ? "已儲存為常用忌口。" : "已清除常用忌口。";
  } catch (error) {
    status.textContent = error.message;
  }
}));
$("#dinner-history")?.addEventListener("change", event => {
  if (plannerBusy || plannerClassifying) { event.target.value = ""; return; }
  const saved = dinnerArchives()[event.target.value]; if (!saved) return;
  saveConversation(); ++planGeneration; lastPlan = undefined; acceptedDinnerOptions = undefined; activePublicRecipe = undefined; activeReceiptMeal = undefined;
  $("#plans").innerHTML = ""; $("#ask").value = "";
  sessionStorage.setItem(conversationStorageKey, JSON.stringify(saved)); restoreConversation();
});
$("#plans")?.addEventListener("click", event => {
  const choice = event.target.closest("[data-dinner-choice]");
  if (!choice || plannerBusy || !acceptedDinnerOptions) return;
  const text = choice.dataset.dinnerChoice === "public" ? "改成公開食譜，仍想用" + acceptedDinnerOptions.focus : "依現有食材做私房食譜";
  void sendPlannerRequest(text, {message:text, previous:acceptedDinnerOptions}, "/api/ask");
});
$("#new-dinner-chat")?.addEventListener("click", () => {
  if (plannerBusy || plannerClassifying) return;
  resetDinnerConversation();
  $("#ask").focus();
});
$("#ask-form").addEventListener("submit", async event => {
  event.preventDefault();
  const raw = $("#ask").value;
  const text = raw.trim();
  if (!text || plannerBusy || plannerComposing || plannerClassifying) return;
  const moreRecipes = isMoreRecipeRequest(text);
  if (!moreRecipes && (acceptedDinnerOptions || activePublicRecipe || plannerMessages.length)) {
    plannerClassifying = true;
    $("#send-ask").disabled = true;
    $("#new-dinner-chat").disabled = true;
    $("#planner-chat-status").hidden = false;
    let fresh = /重新開始|新對話|下一道|另一道|新一道|換一道|接下來/.test(text);
    try {
      if (!fresh) fresh = (await call("/api/dinner-intent", {message:text, previous:acceptedDinnerOptions,
        history:conversationHistory(), active_recipe:!!activePublicRecipe})).new_topic === true;
    } catch (_) { /* Explicit reset remains available even if classification fails. */ }
    finally {
      plannerClassifying = false;
      $("#send-ask").disabled = false;
      $("#new-dinner-chat").disabled = false;
      $("#planner-chat-status").hidden = true;
    }
    if (fresh && !(acceptedDinnerOptions?.awaiting && acceptedDinnerOptions.focus && text.includes(acceptedDinnerOptions.focus))) resetDinnerConversation({clearInput:false});
    if (/^(重新開始|新對話)[。！!\s]*$/.test(text)) { $("#ask").value = ""; return; }
  }
  if (!moreRecipes && activePublicRecipe && !/(私房|家傳|家庭食譜|公開食譜|網路食譜|線上食譜|不限來源)/.test(text)) {
    void sendPublicRecipeQuestion(text, raw);
    return;
  }
  if (activePublicRecipe) { activePublicRecipe = undefined; saveConversation(); }
  const current = acceptedDinnerOptions || options();
  const previous = {...current, excludes: Array.isArray(current.excludes) ? [...current.excludes]
    : current.excludes.split(/[、，,；;]/).map(value => value.trim()).filter(Boolean)};
  void sendPlannerRequest(text, {message:text, previous}, '/api/ask', raw);
});
$("#ask").addEventListener('compositionstart', () => { plannerComposing = true; });
$("#ask").addEventListener('compositionend', () => { plannerComposing = false; });
$("#ask").addEventListener('keydown', event => {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || plannerComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!plannerBusy && !plannerClassifying && !event.repeat && $("#ask").value.trim()) $("#ask-form").requestSubmit($("#send-ask"));
});
$("#chat-starters")?.addEventListener('click', event => {
  const button = event.target.closest('[data-chat-prompt]');
  if (!button) return;
  $("#ask").value = button.dataset.chatPrompt.slice(0, 400);
  $("#ask").focus();
});
$("#chat-add-food")?.addEventListener("click", () => {
  if ($("#receipt").disabled) {
    setReceiptStatus("正在辨識上一張照片，完成後就會顯示預覽。");
    return;
  }
  $("#receipt").click();
});
$("#chat-open-recipes")?.addEventListener("click", () => openView("recipes"));

function setReceiptStatus(message = "") {
  for (const id of ["receipt-status", "chat-receipt-status"]) {
    const node = $("#" + id);
    node.textContent = message;
    node.hidden = !message;
  }
}

function setReceiptPreviewAvailable(available) {
  $("#open-receipt-preview").hidden = !available;
  $("#chat-open-receipt-preview").hidden = !available;
}

$("#sample").addEventListener("click", event => whileBusy(event.currentTarget, async () => {
  const request = ++receiptUploadGeneration;
  const generation = dialogGeneration;
  setReceiptStatus();
  setReceiptPreviewAvailable(false);
  pendingReceiptPreview = undefined;
  const preview = await call("/api/demo-receipt", {});
  if (request === receiptUploadGeneration && generation === dialogGeneration) showPreview(preview, "/demo-receipt.png", true);
}));
$("#manual").addEventListener("click", () => showPreview({
  source: "登記食材", rows: [{}], preview_id: crypto.randomUUID()
}));
$("#receipt").addEventListener("change", event => {
  const input = event.currentTarget;
  const file = input.files[0];
  if (!file) return;
  input.value = "";
  const request = ++receiptUploadGeneration;
  const generation = dialogGeneration;
  setReceiptPreviewAvailable(false);
  pendingReceiptPreview = undefined;
  const csv = /\.csv$/i.test(file.name);
  const uploadButton = $("#chat-add-food");
  const uploadLabel = uploadButton.textContent;
  uploadButton.disabled = true;
  uploadButton.textContent = csv ? "讀取清單中…" : "辨識照片中…";
  setReceiptStatus(csv ? "正在讀取清單…" : "正在讀取照片…");
  const reminder = setTimeout(() => {
    if (request === receiptUploadGeneration && input.disabled) {
      setReceiptStatus("仍在辨識照片，完成後會自動顯示預覽。");
    }
  }, 15000);
  void whileBusy(input, async () => {
    if (file.size > (csv ? 256 * 1024 : 4 * 1024 * 1024)) {
      throw new Error(csv ? "請選擇 256 KB 以內的 CSV。" : "請選擇 4 MB 以內的照片。");
    }
    const encoded = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1]);
      reader.onerror = () => reject(new Error("讀取檔案失敗。"));
      reader.onabort = () => reject(new Error("檔案讀取已中斷，請重新選擇照片。"));
      reader.readAsDataURL(file);
    });
    setReceiptStatus(csv ? "正在讀取清單…" : "正在辨識照片，完成後會顯示待核對的食材。");
    const preview = await call("/api/receipt", {name: file.name, base64: encoded});
    const photo = preview.receipt_flow ? 'data:image/' + (encoded.startsWith('/9j/') ? 'jpeg' : 'png') + ';base64,' + encoded : '';
    if (request !== receiptUploadGeneration) return;
    if (generation !== dialogGeneration) {
      setReceiptStatus(csv ? "清單已讀取。" : "照片辨識已完成。");
      pendingReceiptPreview = {preview, photo};
      setReceiptPreviewAvailable(true);
      return;
    }
    setReceiptStatus();
    showPreview(preview, photo);
  }, error => {
    if (request !== receiptUploadGeneration) return;
    setReceiptStatus(error.message);
  }).finally(() => {
    clearTimeout(reminder);
    uploadButton.disabled = false;
    uploadButton.textContent = uploadLabel;
  });
});
for (const id of ["open-receipt-preview", "chat-open-receipt-preview"]) {
  $("#" + id).addEventListener("click", () => {
    if (!pendingReceiptPreview) return;
    const {preview, photo} = pendingReceiptPreview;
    pendingReceiptPreview = undefined;
    setReceiptPreviewAvailable(false);
    setReceiptStatus();
    showPreview(preview, photo);
  });
}
$("#plans").addEventListener("click", event => {
  const recheck = event.target.closest("[data-recheck-receipt-meal]");
  if (recheck && activeReceiptMeal && !plannerBusy) {
    const receipt = activeReceiptMeal;
    void whileBusy(recheck, async () => {
      setPlannerBusy(true);
      try { await replanReceiptMeal({...receipt, options:options(), refresh:true}); }
      finally { setPlannerBusy(false); }
    });
    return;
  }
  const publicButton = event.target.closest("[data-public-dish]");
  if (publicButton) {
    const plan = lastPlan;
    const recipe = plan?.public_suggestions?.find(item => String(item.id) === publicButton.dataset.publicDish);
    if (recipe) openPublicRecipeDetail(publicButton, recipe, () => lastPlan === plan && currentView() === "fridge");
    return;
  }
  if (event.target.closest("[data-end-public-recipe]")) {
    activePublicRecipe = undefined;
    saveConversation();
    ++planGeneration;
    $("#planner-options").hidden = false;
    $("#plans").replaceChildren();
    if (acceptedDinnerOptions) void refreshStockPlan();
    $("#ask").focus();
    return;
  }
  const alternative = event.target.closest("[data-alternative-focus]");
  if (alternative) {
    whileBusy(alternative, () => replan({...lastPlan.options, focus: alternative.dataset.alternativeFocus},
      "/api/plan", true));
    return;
  }
  const button = event.target.closest("[data-dish]");
  if (button) showDish(button.dataset.dish);
});
$("#journal").addEventListener("click", handleHistoryAction);
function recipeFreshnessNote(result) {
  return result.cached ? '<p class="recipe-update-note">暫時顯示先前的搜尋結果</p>' : "";
}

function localizedRecipeName(recipe) {
  return typeof recipe?.name_zh === "string" && recipe.name_zh.trim() ? recipe.name_zh : recipe?.name || "未命名料理";
}

function recipeLanguageNote(result) {
  if (["original", "partial"].includes(result.language)) return '<p class="recipe-language-note">部分內容暫以原文顯示</p>';
  return "";
}

function discoveryNotice(found) {
  if (found.error_code === "unsupported_query") {
    const query = typeof found.query === "string" && found.query ? '「' + safe(found.query) + '」' : '這項食材';
    return '<p class="empty">目前無法用' + query + '搜尋公開食譜。請試試食材建議中的名稱。</p>';
  }
  if (found.error_code === "no_results") return '<p class="empty">這項食材還沒有找到食譜，可以換一項食材試試。</p>';
  return '<p class="inline-error">食譜暫時無法讀取，請稍後再試。</p>';
}

let recipeDialogRequest = 0;

function recipeDialogGuard() {
  const request = ++recipeDialogRequest;
  const dialogAtStart = dialogGeneration;
  return () => request === recipeDialogRequest && dialogAtStart === dialogGeneration;
}

function displayRecipeUnit(unit) { return ({g:"克",kg:"公斤",mL:"毫升",L:"公升",顆:"顆"})[unit] || unit; }

function missingRecipeAmount(row) {
  if (typeof row.missing === "number") return row.missing + " " + displayRecipeUnit(row.unit);
  return row.measure_zh || row.measure || "份量待確認";
}

function publicRecipeSummary(report) {
  const missing = report.rows.filter(row => row.status === "missing");
  const check = report.rows.filter(row => row.status === "check");
  const lines = ["以「" + report.name + "」原食譜的份量試算。"];
  if (missing.length) lines.push("還需準備 " + missing.map(row => row.name + " " + missingRecipeAmount(row)).join("、") + "。");
  if (check.length) lines.push("還要核對這些份量：" + check.map(row => row.name).join("、") + "。");
  if (report.rows.every(row => row.status === "available" || row.status === "optional")) {
    lines.push(report.rows.some(row => row.status === "available") ? "主要食材的庫存足夠。" : "這份食譜只列出了選用食材。");
  }
  return lines.join("\n");
}

function publicRecipeResults(report) {
  const parts = [
    ["missing", "還需準備", row => safe(missingRecipeAmount(row))],
    ["check", "份量或單位待核對", row => '食譜 ' + safe(row.measure || "未標明")
      + (row.stock?.length ? ' · 庫存 ' + row.stock.map(formatAmount).join("、") : "")],
    ["available", "庫存足夠", row => safe(row.needed) + " " + safe(row.unit)],
    ["optional", "裝飾或選用", row => safe(row.measure || "可依需求準備")],
  ];
  const groups = parts.map(([kind, label, describe]) => {
    const rows = report.rows.filter(row => row.status === kind);
    if (!rows.length) return "";
    const listing = '<ul class="ingredient-list">' + rows.map(row => '<li><span>' + safe(row.name)
      + '</span><span>' + describe(row) + '</span></li>').join("") + '</ul>';
    return kind === "available" || kind === "optional"
      ? '<details><summary>' + label + ' ' + rows.length + ' 項</summary>' + listing + '</details>'
      : '<section><h4>' + label + '</h4>' + listing + '</section>';
  });
  return '<p class="meta">依原食譜份量試算</p>' + groups.join("");
}

function renderPublicRecipePlan(report) {
  if (activeReceiptMeal) {
    activeReceiptMeal = undefined;
    saveConversation();
  }
  $("#planner-options").hidden = true;
  renderExecution(report);
  $("#plans").innerHTML = '<section class="public-recipe-estimate"><div class="public-recipe-heading">'
    + '<h3>' + safe(report.name) + '</h3><button type="button" class="text-button" data-end-public-recipe>'
    + '結束討論這道菜</button></div>' + publicRecipeResults(report) + '</section>';
}

async function refreshPublicRecipePlan(question = "", history = []) {
  const active = activePublicRecipe;
  const generation = ++planGeneration;
  const body = {recipe: active.recipe};
  if (question) Object.assign(body, {message: question, history});
  const result = question ? await requestConversation("/api/public-recipe/plan", body) : await call("/api/public-recipe/plan", body);
  if (generation !== planGeneration || active !== activePublicRecipe) return;
  renderPublicRecipePlan(result);
  return result;
}

async function sendPublicRecipeQuestion(text, raw) {
  const history = conversationHistory();
  setPlannerBusy(true);
  const entry = appendPlannerMessage("user", text, false, false);
  if ($("#ask").value === raw) $("#ask").value = "";
  try {
    const report = await refreshPublicRecipePlan(text, history);
    if (!report) return;
    const answer = report.assistant_reply || publicRecipeSummary(report);
    entry.committed = true;
    appendPlannerMessage("assistant", answer);
    if ($("#ask").value === raw) $("#ask").value = "";
  } catch (error) {
    if (error.execution) renderExecution(error);
    if (!$("#ask").value) $("#ask").value = raw;
    appendPlannerMessage("assistant", "這次沒有完成食譜討論。" + error.message, true);
  } finally {
    setPlannerBusy(false);
    scrollPlannerConversation(true);
    if (currentView() === "fridge") $("#ask")?.focus?.({preventScroll:true});
  }
}

function connectRecipeEstimate(recipe, generation) {
  const calculate = $("#calculate-recipe-shortage");
  const proceed = $("#continue-recipe-chat");
  const status = $("#recipe-shortage-status");
  const current = () => generation === dialogGeneration && $("#dialog").open;
  let result;
  calculate.addEventListener("click", () => whileBusy(calculate, async () => {
    proceed.disabled = true;
    status.textContent = "正在比對冰箱庫存…";
    try {
      const report = await call("/api/public-recipe/plan", {recipe});
      if (!current()) return;
      result = report;
      $("#recipe-shortage-results").innerHTML = publicRecipeResults(report);
      status.textContent = "試算完成。";
      calculate.textContent = "重新試算";
      proceed.hidden = false;
      proceed.disabled = false;
    } catch (error) {
      if (current()) status.textContent = error.message;
    }
  }));
  proceed.addEventListener("click", () => {
    if (!current() || !result || proceed.disabled) return;
    if (plannerBusy) {
      status.textContent = "晚餐助理正在回覆上一則訊息，完成後可繼續。";
      return;
    }
    ++planGeneration;
    const prompt = "我想做「" + result.name + "」，一起看看缺少哪些食材。";
    const summary = publicRecipeSummary(result);
    activePublicRecipe = {recipe};
    closeDialog();
    openView("fridge");
    appendPlannerMessage("user", prompt);
    appendPlannerMessage("assistant", summary);
    renderPublicRecipePlan(result);
    scrollPlannerConversation(true);
  });
}

function renderDiscovery(found) {
  const hasData = Boolean(found.live || found.cached);
  discoveredRecipes = hasData && Array.isArray(found.results) ? found.results.filter(row => row && validRecipeId(row.id)) : [];
  const total = found.total !== undefined && found.total !== null && Number.isFinite(Number(found.total)) && Number(found.total) >= 0
    ? Math.floor(Number(found.total)) : null;
  const counts = total === null ? '這次顯示 ' + discoveredRecipes.length + ' 道' : '共找到 ' + total.toLocaleString('zh-TW') + ' 道 · 這次顯示 ' + discoveredRecipes.length + ' 道';
  $("#discover-results").innerHTML = recipeFreshnessNote(found)
    + (hasData ? '<p class="search-result-count">' + safe(counts) + '</p>'
      : discoveryNotice(found))
    + (hasData && found.search_mode === "recipe_name" ? '<p class="recipe-update-note">以下依菜名搜尋，請核對需要的食材。</p>' : '')
    + (discoveredRecipes.length ? '<ul class="recipe-results">' + discoveredRecipes.map(row => {
      const originalName = !(typeof row.name_zh === "string" && row.name_zh.trim()) && /[A-Za-z]/.test(row.name || "");
      const title = safe(localizedRecipeName(row));
      return '<li><strong>' + title
      + (originalName ? ' <span class="recipe-original-label">原文菜名</span>' : '') + '</strong>'
      + ' <button type="button" class="text-button" data-meal="' + safe(row.id)
      + '" aria-label="查看做法，' + title + '">查看做法</button></li>';
    }).join("") + '</ul>'
      : (hasData ? '<p class="empty">這項食材還沒有找到食譜，可以換一項食材試試。</p>' : ''));
}

$("#discover-form").addEventListener("submit", event => {
  event.preventDefault();
  const input = $("#external-ingredient");
  const query = input.value.trim();
  if (!query) {
    notify("請先輸入想找的食材。");
    input.focus();
    return;
  }
  input.value = query;
  prepareRecipeLocale();
  whileBusy(event.submitter, async () => {
    const node = $("#discover-results");
    const generation = ++discoveryGeneration;
    manualDiscovery = true;
    clearDiscovery();
    node.textContent = "正在查食譜…";
    let found;
    try {
      found = await call("/api/discover", {ingredient:query});
      if (generation !== discoveryGeneration) return;
      if (!found.live && !found.cached && found.browser_fallback && generation === discoveryGeneration) {
        node.textContent = "正在讀取食譜…";
      }
      found = await resolvePublicRecipes(found, found.query || query);
    } catch (error) {
      if (generation !== discoveryGeneration) return;
      node.innerHTML = '<p class="inline-error">食譜暫時無法讀取，請稍後再試。</p>';
      return;
    }
    if (generation !== discoveryGeneration) return;
    renderDiscovery(found);
  });
});
function publicRecipeDetailText(meal, selected) {
  const originalUrl = [meal.source_url, meal.url, selected?.url].map(publicRecipeUrl).find(Boolean);
  const instructions = typeof meal.instructions_zh === "string" && meal.instructions_zh.trim() ? meal.instructions_zh.trim()
    : typeof meal.instructions === "string" ? meal.instructions.trim() : "";
  const preferredSteps = Array.isArray(meal.steps_zh) ? meal.steps_zh : meal.steps;
  const steps = Array.isArray(preferredSteps) ? preferredSteps.filter(step => typeof step === "string" && step.trim()) : [];
  const originalIngredients = Array.isArray(meal.ingredients) ? meal.ingredients : [];
  const ingredients = originalIngredients.map((item, index) => ({...item,
    name:meal.ingredients_zh?.[index]?.name || item.name_zh || item.name,
    measure:meal.ingredients_zh?.[index]?.measure || item.measure_zh || item.measure}));
  const originalInstructions = typeof meal.instructions === "string" ? meal.instructions.trim() : "";
  const originalSteps = Array.isArray(meal.steps) ? meal.steps.filter(step => typeof step === "string" && step.trim()) : [];
  const originalText = (["partial", "original"].includes(meal.language) || meal.name_zh || meal.instructions_zh || meal.ingredients_zh || meal.steps_zh)
    ? '<details class="recipe-original"><summary>查看原文</summary><p class="meta">' + safe(meal.name || selected?.name || "") + '</p>'
      + '<ul class="ingredient-list">' + originalIngredients.map(item => '<li><span>' + safe(item.name) + '</span><span>'
        + safe(item.measure || "份量待確認") + '</span></li>').join("") + '</ul>'
      + (originalInstructions ? '<p class="recipe-instructions">' + safe(originalInstructions) + '</p>'
        : originalSteps.length ? '<ol>' + originalSteps.map(step => '<li>' + safe(step) + '</li>').join("") + '</ol>' : '') + '</details>' : "";
  const title = localizedRecipeName(meal.name || meal.name_zh ? meal : selected);
  const html = '<ul class="ingredient-list">'
    + ingredients.map(item => '<li><span>' + safe(item.name) + '</span><span>'
      + safe(item.measure || "份量待確認") + '</span></li>').join("") + '</ul>'
    + (instructions ? '<h3>做法</h3><p class="recipe-instructions">' + safe(instructions) + '</p>'
      : steps.length ? '<h3>做法</h3><ol>' + steps.map(step => '<li>' + safe(step) + '</li>').join('') + '</ol>'
      : '<p class="plan-note">完整做法請至原始食譜查看。</p>')
    + originalText
    + (originalUrl ? '<p><a href="' + safe(originalUrl) + '" target="_blank" rel="noreferrer">開啟原始食譜</a></p>' : '');
  return {title, ingredients, html};
}
function openPublicRecipeDetail(button, selected, stillSelected) {
  const mealId = String(selected.id);
  if (!validRecipeId(mealId)) return;
  prepareRecipeLocale();
  const canOpen = recipeDialogGuard();
  const isCurrent = () => stillSelected() && canOpen();
  whileBusy(button, async () => {
    let meal;
    try {
      meal = await call("/api/details", {meal_id: mealId});
      if (!isCurrent()) return;
      if (typeof RecipeBrowser !== "undefined") meal = await RecipeBrowser.details(meal, mealId);
    } catch (_) {
      meal = {live:false};
    }
    if (!isCurrent()) return;
    if (!meal.live && !meal.cached) {
      const sourceUrl = publicRecipeUrl(selected.url);
      dialog(localizedRecipeName(selected), '<p class="inline-error" role="alert">暫時無法讀取這道食譜的做法。</p>'
        + (sourceUrl ? '<p><a href="' + safe(sourceUrl) + '" target="_blank" rel="noreferrer">開啟原始食譜</a></p>' : ''));
      return;
    }
    const originalIngredients = Array.isArray(meal.ingredients) ? meal.ingredients : [];
    const translateDetail = typeof RecipeLocale !== "undefined";
    const initial = selected.name_zh && !meal.name_zh ? {...meal, name_zh:selected.name_zh} : meal;
    const display = publicRecipeDetailText(initial, selected);
    const estimate = originalIngredients.length ? '<section class="public-recipe-estimate" aria-label="食材缺口試算">'
      + '<div class="public-recipe-buttons"><button type="button" class="primary" id="calculate-recipe-shortage">試算缺少的食材</button>'
      + '<button type="button" class="secondary" id="continue-recipe-chat" hidden>這道想做，帶到晚餐對話</button></div>'
      + '<p id="recipe-shortage-status" class="meta" role="status"></p><div id="recipe-shortage-results"></div></section>' : "";
    const language = translateDetail
      ? '<p class="recipe-language-note" id="public-recipe-language" role="status">正在翻譯，先顯示原文</p>'
      : recipeLanguageNote(meal);
    const detailGeneration = dialog(display.title, recipeFreshnessNote(meal) + language + estimate
      + '<div id="public-recipe-copy">' + display.html + '</div>');
    const recipe = {id:mealId, name:display.title.slice(0, 180),
      ingredients:originalIngredients.map((item, index) => ({name:item.name, measure:item.measure || "",
        label:display.ingredients[index].name.slice(0, 180),
        display_measure:(display.ingredients[index].measure || "").slice(0, 180)}))};
    if (estimate) connectRecipeEstimate(recipe, detailGeneration);
    if (!translateDetail) return;
    void Promise.resolve().then(() => RecipeLocale.localizeDetail(initial, mealId))
      .catch(() => ({...initial, language:"original"}))
      .then(localized => {
        if (!stillSelected() || detailGeneration !== dialogGeneration || !$("#dialog").open) return;
        const current = publicRecipeDetailText(localized, selected);
        $("#dialog-title").textContent = current.title;
        $("#public-recipe-copy").innerHTML = current.html;
        const note = $("#public-recipe-language");
        note.textContent = localized.language === "zh-Hant" ? "" : "部分內容暫以原文顯示";
        note.hidden = !note.textContent;
        recipe.name = current.title.slice(0, 180);
        recipe.ingredients.forEach((item, index) => {
          item.label = current.ingredients[index].name.slice(0, 180);
          item.display_measure = (current.ingredients[index].measure || "").slice(0, 180);
        });
      });
  });
}
$("#discover-results").addEventListener("click", event => {
  const button = event.target.closest("[data-meal]");
  if (!button) return;
  const selected = discoveredRecipes.find(row => String(row.id) === button.dataset.meal);
  const generation = discoveryGeneration;
  if (selected) openPublicRecipeDetail(button, selected, () => generation === discoveryGeneration);
});
$("#external-ingredient").addEventListener("input", () => {
  ++discoveryGeneration;
  manualDiscovery = true;
  clearDiscovery();
});

async function loadRecipeAgentStatus() {
  const feedback = $("#recipe-agent-status");
  try {
    const settings = await call("/api/recipe-status");
    const available = settings.agent_mcp === true;
    $("#recipe-agent-question").disabled = !available;
    $("#recipe-agent-send").disabled = !available;
    feedback.hidden = available;
    feedback.textContent = available ? "" : settings.agent_mcp_message || "啟用 AI 模型和 MCP 後即可使用。";
  } catch (_) {
    feedback.textContent = "暫時無法確認 AI 查詢狀態。";
  }
}

function recipeAgentTrace(result) {
  const host = typeof result.mcp_host === "string" ? result.mcp_host.trim() : "";
  const completedCalls = Array.isArray(result.tool_calls) ? result.tool_calls.filter(entry =>
    typeof entry?.name === "string" && entry.name && entry.arguments &&
    typeof entry.arguments === "object" && !Array.isArray(entry.arguments)) : [];
  if (!host && !completedCalls.length) return "";

  const argumentPreview = values => '<pre>' + safe(JSON.stringify(values, null, 2)) + '</pre>';
  const callRows = completedCalls.map(entry => {
    const original = argumentPreview(entry.arguments);
    const sent = entry.sent_arguments;
    const argumentsHtml = sent && typeof sent === "object" && !Array.isArray(sent)
      ? '<div class="meta">模型產生的參數</div>' + original
        + '<div class="meta">送到 MCP 的參數</div>' + argumentPreview(sent)
      : original;
    return '<li><code>' + safe(entry.name) + '</code>' + argumentsHtml + '</li>';
  }).join('');
  return '<details class="recipe-agent-trace"><summary>MCP 呼叫明細</summary>'
    + (host ? '<p class="meta">伺服器 <code>' + safe(host) + '</code></p>' : '')
    + (callRows ? '<ol>' + callRows + '</ol>' : '') + '</details>';
}

function recipeAgentAnswer(text) {
  const answer = typeof text === "string" && text.trim() ? text : "沒有取得可顯示的回覆。";
  const links = /\[([^\]\r\n]{1,180})\]\((https?:\/\/[^\s<>"()]+)\)|(https?:\/\/[^\s<>"()[\]{}]+)/giu;
  let html = "", end = 0;
  for (const match of answer.matchAll(links)) {
    const candidate = match[2] || match[3].replace(/[.,;:!?，。；：！？、]+$/u, "");
    const url = publicRecipeUrl(candidate);
    if (!url) continue;
    html += safe(answer.slice(end, match.index)) + '<a href="' + safe(url)
      + '" target="_blank" rel="noreferrer">' + safe(match[1] || candidate) + '</a>';
    if (match[3]) html += safe(match[3].slice(candidate.length));
    end = match.index + match[0].length;
  }
  return html + safe(answer.slice(end));
}

$("#recipe-agent-form").addEventListener("submit", event => {
  event.preventDefault();
  const button = $("#recipe-agent-send");
  const message = $("#recipe-agent-question").value.trim();
  if (button.disabled || !message) return;
  const output = $("#recipe-agent-results");
  void whileBusy(button, async () => {
    output.textContent = "AI 正在查詢食譜…";
    try {
      const result = await call("/api/agent/recipes", {message});
      const tools = Array.isArray(result.tools_used) ? result.tools_used.filter(name => typeof name === "string" && name) : [];
      const transport = result.transport || (tools.length ? "MCP" : "");
      output.innerHTML = '<p class="recipe-agent-answer">' + recipeAgentAnswer(result.text) + '</p>'
        + (result.mcp_fallback ? '<p class="meta">遠端食譜服務暫時無法使用，這次已透過本機 MCP 查詢。</p>' : '')
        + (transport ? '<p class="meta">' + safe([transport, ...tools].join(' · ')) + '</p>' : '')
        + recipeAgentTrace(result);
    } catch (error) {
      output.innerHTML = '<p class="inline-error">' + safe(error.message) + '</p>';
    }
  });
});

function showFamilyCatalog(recipes, previousIndex, scrollTop = 0) {
  dialog("我家的食譜本", '<p class="meta">這些是我們家的特色口味。點開翻閱做法，想煮時再依庫存規劃。</p>'
    + '<button class="secondary" id="new-recipe-from-book" type="button">新增食譜</button>'
    + '<ul class="recipe-results family-recipes">' + recipes.map((recipe, index) =>
      '<li><strong>' + safe(recipe.name) + '</strong>'
      + (recipe.family_note ? '<span class="meta">' + safe(recipe.family_note) + '</span>' : '')
      + '<button class="text-button" type="button" data-family-recipe="' + index + '" aria-label="翻看做法，' + safe(recipe.name)
      + '">翻看做法</button></li>').join("") + '</ul>');
  $("#dialog").scrollTop = scrollTop;
  if (previousIndex !== undefined) $('[data-family-recipe="' + previousIndex + '"]')?.focus({preventScroll:true});
  $("#new-recipe-from-book").addEventListener("click", () => {
    const position = $("#dialog").scrollTop;
    showFamilyRecipeForm(() => showFamilyCatalog(recipes, undefined, position));
  });
  $(".family-recipes").addEventListener("click", event => {
    const button = event.target.closest("[data-family-recipe]");
    if (!button) return;
    const index = Number(button.dataset.familyRecipe);
    showFamilyRecipe(recipes, index, $("#dialog").scrollTop);
  });
}

function showFamilyRecipe(recipes, index, previousScroll = 0) {
  const recipe = recipes[index];
  if (!recipe) return;
  const ingredients = Object.entries(recipe.ingredients || {}).map(([name, quantity]) => ({name, quantity, unit:recipe.units?.[name] || "單位待確認"}));
  dialog(recipe.name, '<p class="meta">家庭私房食譜 · ' + safe(recipe.servings) + ' 人份 · 約 ' + safe(recipe.minutes) + ' 分鐘</p>'
    + (recipe.family_note ? '<p class="family-note">' + safe(recipe.family_note) + '</p>' : '')
    + '<ul class="ingredient-list">' + ingredients.map(item => '<li><span>' + safe(item.name) + '</span><span>' + formatAmount(item) + '</span></li>').join("") + '</ul>'
    + '<h3>做法</h3><ol>' + (recipe.steps || []).map(step => '<li>' + safe(step) + '</li>').join("") + '</ol>'
    + '<div class="dialog-actions"><button type="button" id="back-to-family" class="secondary">返回食譜本</button>'
    + '<button type="button" id="plan-family-recipe" class="primary">用庫存試算這道菜</button></div>');
  $("#dialog").scrollTop = 0;
  $("#close-dialog").focus({preventScroll:true});
  $("#back-to-family").addEventListener("click", () => showFamilyCatalog(recipes, index, previousScroll));
  $("#plan-family-recipe").addEventListener("click", () => {
    if (plannerBusy) {
      const feedback = $("#dialog-error");
      feedback.textContent = "晚餐助理正在規劃，請稍後再試。";
      feedback.hidden = false;
      return;
    }
    const settings = acceptedDinnerOptions || options();
    closeDialog();
    openView("fridge");
    void sendPlannerRequest("用目前庫存試算「" + recipe.name + "」", {...settings, recipe_source:"private", recipe_id:recipe.id}, "/api/plan");
  });
}

function familyIngredientRow() {
  return '<div class="family-ingredient-row"><label>食材<input data-field="name" required maxlength="35" '
    + 'list="family-stock-names" autocomplete="off"></label><label>數量<input data-field="quantity" '
    + 'type="number" min=".000001" step="any" inputmode="decimal" required></label>'
    + '<label>單位<select data-field="unit" required><option value="">請選擇</option>'
    + ["g", "kg", "mL", "L", "顆"].map(unit => '<option>' + unit + '</option>').join("")
    + '</select></label><button class="text-button" type="button" data-remove-ingredient>移除</button></div>';
}

function showFamilyRecipeForm(back) {
  const stockNames = new Set([...(pantryState?.ingredients || []), ...(pantryState?.lots || []).map(lot => lot.name)]);
  const generation = dialog("新增家庭食譜", '<form id="family-recipe-form" class="dialog-form"><fieldset>'
    + '<label>食譜名稱<input id="new-family-name" name="name" maxlength="60" required></label>'
    + '<div class="family-recipe-timing"><label>原食譜份數<input name="servings" type="number" min="1" max="99" value="2" required></label>'
    + '<label>烹調時間（分鐘）<input name="minutes" type="number" min="1" max="9999" required></label></div>'
    + '<h3>食材與用量</h3><div id="family-ingredient-rows">' + familyIngredientRow() + '</div>'
    + '<datalist id="family-stock-names">' + [...stockNames].map(name => '<option value="' + safe(name) + '"></option>').join("") + '</datalist>'
    + '<button class="secondary" id="add-family-ingredient" type="button">加入食材</button>'
    + '<label>做法<textarea name="steps" rows="5" maxlength="6000" required placeholder="每行寫一個步驟"></textarea></label>'
    + '<label>家庭筆記（選填）<textarea name="family_note" rows="2" maxlength="300"></textarea></label>'
    + '<div class="dialog-actions">' + (back ? '<button id="cancel-new-family-recipe" class="secondary" type="button">返回食譜本</button>' : '')
    + '<button type="submit" class="primary">儲存到家庭食譜本</button></div></fieldset></form>');
  $("#dialog").scrollTop = 0;
  $("#new-family-name").focus({preventScroll:true});
  if (back) $("#cancel-new-family-recipe").addEventListener("click", back);
  const form = $("#family-recipe-form");
  const fields = form.querySelector("fieldset");
  const ingredientRows = $("#family-ingredient-rows");
  const add = $("#add-family-ingredient");
  const actionId = crypto.randomUUID();
  const rows = () => [...ingredientRows.querySelectorAll(".family-ingredient-row")];
  const sync = () => {
    add.disabled = rows().length >= 25;
    ingredientRows.querySelectorAll("[data-remove-ingredient]").forEach(button => { button.disabled = rows().length <= 1; });
  };
  sync();
  add.addEventListener("click", () => {
    if (add.disabled) return;
    ingredientRows.insertAdjacentHTML("beforeend", familyIngredientRow());
    sync();
    ingredientRows.lastElementChild.querySelector('[data-field="name"]').focus();
  });
  ingredientRows.addEventListener("click", event => {
    const remove = event.target.closest("[data-remove-ingredient]");
    if (!remove || rows().length <= 1) return;
    remove.closest(".family-ingredient-row").remove();
    sync();
    add.focus();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (fields.disabled) return;
    const input = new FormData(form);
    const ingredients = rows().map(row => Object.fromEntries(["name", "quantity", "unit"].map(name =>
      [name, row.querySelector('[data-field="' + name + '"]').value.trim()])));
    const request = {action_id:actionId, name:input.get("name").trim(), family_note:input.get("family_note").trim(),
      servings:Number(input.get("servings")), minutes:Number(input.get("minutes")), ingredients,
      steps:input.get("steps").split(/\r?\n/).map(step => step.trim()).filter(Boolean)};
    fields.disabled = true;
    $("#dialog-error").hidden = true;
    void whileBusy(null, async () => {
      try {
        const saved = await call("/api/family-recipes", request);
        if (generation === dialogGeneration && $("#dialog").open) {
          showFamilyRecipe(saved.recipes, saved.recipes.findIndex(recipe => recipe.id === saved.recipe.id));
        }
        notify("已將「" + saved.recipe.name + "」存入家庭食譜本。");
      } finally {
        fields.disabled = false;
      }
    });
  });
}

$("#add-family-recipe").addEventListener("click", () => showFamilyRecipeForm());

$("#family-catalog").addEventListener("click", event => {
  const canOpen = recipeDialogGuard();
  void whileBusy(event.currentTarget, async () => {
    try {
      const catalog = await call("/api/family-recipes");
      if (canOpen()) showFamilyCatalog(catalog.recipes || []);
    } catch (error) {
      if (canOpen()) throw error;
    }
  });
});
$("#nav-toggle").addEventListener("click", () => setNavigationMenu($("#primary-nav").hidden));
$("#primary-nav").addEventListener("click", event => {
  const target = event.target.closest("a[href]");
  if (!target) return;
  if (target.getAttribute("aria-current") === "page" && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
    event.preventDefault();
  }
  setNavigationMenu(false, true);
});
$("#nav-menu").addEventListener("focusout", event => {
  if (!$("#primary-nav").hidden && !event.currentTarget.contains(event.relatedTarget)) setNavigationMenu(false);
});
document.addEventListener("keydown", event => {
  if (event.key !== "Escape" || event.defaultPrevented || $("#primary-nav").hidden) return;
  event.preventDefault();
  setNavigationMenu(false, true);
});
if (typeof window !== "undefined") {
  syncNavigation();
  window.addEventListener("hashchange", () => syncNavigation(true));
}
loadFilters();
restoreConversation();
restoreRecordConversation();
void loadRecipeAgentStatus();
$("#retry-pantry")?.addEventListener("click", event => loadPantry(event.currentTarget));
const restoreDinnerPlan = Boolean(activePublicRecipe || (acceptedDinnerOptions && !lastPlan));
void loadPantry().then(() => { if (restoreDinnerPlan && !plannerBusy) void refreshStockPlan(); });
