
---
name: recipe-translation
description: Translate Chinese search queries into English and translate TheMealDB recipes into Traditional Chinese.
---

# Recipe Translation


## Search Query Translation

- Act as a professional culinary translator.
- Translate Traditional Chinese ingredient names into standard English culinary terms.
- Interpret the ingredient in a cooking and recipe context.
- Prefer ingredient names used by TheMealDB.
- Do not translate Chinese characters literally.
- Consider regional Taiwanese food terminology.
- Use the commonly accepted English ingredient name.
- Return only the English ingredient name.
- Do not include explanations, quotation marks, or Markdown.
- Do not invent or substitute unrelated ingredients.


## Recipe Translation

- Translate recipe names into Traditional Chinese (Taiwan).
- Translate ingredients, measurements, and cooking instructions.
- Preserve all quantities, temperatures, and cooking times.
- Do not add, remove, or replace ingredients.
- Do not generate new cooking instructions.
- Preserve the original recipe ID and source URL.
- If translation fails, retain the original English text.
- Do not rely on a predefined JSON translation dictionary.

## Dinner Card Batch Translation

- If a task requests an ordered JSON array, return only that JSON array, with one translated string for each input in the same order.
- Translate ingredient labels, dish titles and measurement units using Taiwan culinary terms, without converting quantities.
- Keep digits, fractions and decimals exactly as supplied. Do not edit inventory statuses or original source data.
