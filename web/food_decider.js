"use strict";

(() => {
  const form = $("#food-decider-form");
  const locationInput = $("#food-decider-location");
  const category = $("#food-decider-category");
  const button = $("#food-decider-submit");
  const status = $("#food-decider-status");
  const errorMessage = $("#food-decider-error");
  const results = $("#food-decider-results");
  const number = new Intl.NumberFormat("zh-TW", {maximumFractionDigits:1});

  function showResults({weather, recommendations}, categoryLabel) {
    $("#food-weather-location").textContent = weather.location;
    const summary = [weather.condition];
    if (Number.isFinite(weather.temperature_c)) summary.push(number.format(weather.temperature_c) + " °C");
    $("#food-weather-conditions").textContent = summary.filter(Boolean).join(" · ");
    $("#food-weather-details").textContent = [weather.period, weather.source].filter(Boolean).join(" · ");
    $("#food-decider-suggestions").textContent = "今天的" + categoryLabel + "推薦";
    $("#food-decider-list").replaceChildren(...recommendations.map(({name, reason}) => {
      const item = document.createElement("li");
      const title = document.createElement("h3");
      const description = document.createElement("p");
      title.textContent = name;
      description.textContent = reason;
      item.append(title, description);
      return item;
    }));
    results.hidden = false;
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (button.disabled) return;
    const location = locationInput.value.trim();
    const selectedCategory = category.value;
    const categoryLabel = category.selectedOptions[0].textContent;
    results.hidden = true;
    errorMessage.textContent = "";
    if (!location) {
      errorMessage.textContent = "請輸入地區。";
      locationInput.focus();
      return;
    }
    button.disabled = true;
    status.textContent = "正在查詢 " + location + " 的天氣…";
    try {
      const result = await call("/api/weather-food", {location, category:selectedCategory});
      showResults(result, categoryLabel);
    } catch (error) {
      errorMessage.textContent = error.message || "暫時無法查詢天氣，請稍後再試。";
    } finally {
      status.textContent = "";
      button.disabled = false;
    }
  });
})();
