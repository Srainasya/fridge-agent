
"use strict";

// Translate TheMealDB recipes using the AI translation skill.

var RecipeLocale = (() => {

  function prepare() {
    // No local dictionary or translation cache required.
  }

  function faithfulNumbers(source, translated) {
    const numbers = text =>
      text.normalize("NFKC")
        .replaceAll("⁄", "/")
        .match(/\d+(?:[.,/]\d+)*/g) || [];

    const expected = numbers(source);
    const actual = numbers(translated);

    return expected.length === actual.length &&
      expected.every((number, index) => number === actual[index]);
  }

  async function translate(text) {
    if (typeof text !== "string" || !text.trim()) {
      return "";
    }

    if (/[\u3400-\u9fff]/.test(text)) {
      return text;
    }

    try {
      const response = await fetch("/api/recipe-translate", {
        method: "POST",
        headers: {
          "Content-Type": "application/json"
        },
        body: JSON.stringify({ text: text })
      });

      if (!response.ok) {
        throw new Error("Translation failed");
      }

      const data = await response.json();
      const translated = data.translated;

      if (
        typeof translated !== "string" ||
        !translated.trim() ||
        !faithfulNumbers(text, translated)
      ) {
        return text;
      }

      return translated;

    } catch (error) {
      console.error("AI Translation Error:", error);
      return text;
    }
  }

  async function localizeSearch(found) {
    if (
      !found ||
      found.source !== "TheMealDB" ||
      !Array.isArray(found.results)
    ) {
      return found;
    }

    const results = await Promise.all(
      found.results.map(async row => {
        const translated = await translate(row.name);

        return {
          ...row,
          name_zh: translated
        };
      })
    );

    const complete = results.every(
      row => /[\u3400-\u9fff]/.test(row.name_zh || "")
    );

    return {
      ...found,
      results,
      language: complete ? "zh-Hant" : "partial"
    };
  }

  async function localizeDetail(meal, mealId) {
    if (
      !meal ||
      meal.source !== "TheMealDB" ||
      !Array.isArray(meal.ingredients)
    ) {
      return meal;
    }

    const originalSteps =
      typeof meal.instructions === "string" &&
      meal.instructions.trim()
        ? meal.instructions.trim().split(/[\r\n]+/).filter(Boolean)
        : (meal.steps || []).filter(
            step => typeof step === "string"
          );

    const name = await translate(meal.name || "");

    const ingredients = [];

    for (const item of meal.ingredients) {
      ingredients.push({
        ...item,
        name: await translate(item.name || ""),
        measure: await translate(item.measure || "")
      });
    }

    const steps = [];

    for (const step of originalSteps) {
      steps.push(await translate(step));
    }

    const complete =
      /[\u3400-\u9fff]/.test(name) &&
      ingredients.every(
        item => /[\u3400-\u9fff]/.test(item.name)
      ) &&
      steps.every(
        step => /[\u3400-\u9fff]/.test(step)
      );

    return {
      ...meal,
      name_zh: name,
      ingredients_zh: ingredients,
      steps_zh: steps,
      instructions_zh: steps.join("\n\n"),
      language: complete ? "zh-Hant" : "partial"
    };
  }

  return {
    prepare,
    localizeSearch,
    localizeDetail
  };

})();
