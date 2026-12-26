# Live data tools

This small FastAPI service exposes read-only lookups to KevinBeLLM:

- `/weather`: current weather, a 1–7 day forecast, sun times, UV, and air quality
  from Open-Meteo, and active alerts from the US National Weather Service;
- `/place`: a town and its time zone, from Open-Meteo's place search;
- `/wikipedia` and `/on-this-day`: article introductions, sections, and events;
- `/dictionary`: English definitions from Wiktionary;
- `/earthquakes`: the US Geological Survey catalog;
- `/books`: titles and authors from Open Library;
- `/exchange-rate`: European Central Bank reference rates, through Frankfurter;
- `/huggingface/models`: open AI models by trend, downloads, likes, or release date, from Hugging Face.

When a provider has no answer, or does not respond, the `detail` of the error says
which one and why. The assistant passes that sentence to the model.

It deliberately has no shell, filesystem, model-download, email, or account
tools. Its machine-readable schema remains available at `/openapi.json`.
