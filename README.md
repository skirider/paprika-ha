# paprika-ha

An unofficial [Home Assistant](https://www.home-assistant.io/) Integration for Paprika Recipe Manager.

## Features

### Meal Plans

The integration exposes a Calendar Entity for each of the meal types in the app. Meals on the same day are listed in the order they are planned in Paprika, so a main dish comes before its sides.

#### Recipes in calendar events (optional)

Set **Recipe in calendar events** under the integration's **Configure** button (Settings → Devices & services → Paprika) to put each planned meal's recipe in its calendar event description: prep and cook times, servings, ingredients, directions, notes and a link to the original recipe. Meals added as notes, without a recipe, keep just their name. The formats are:

- **None** (default): the description is just the meal name.
- **HTML**: the recipe as HTML.

**Note:** HTML works best with calendar cards that render HTML, such as the [Week Planner card](https://github.com/FamousWolf/week-planner-card), which shows it when you tap an event. Home Assistant's own calendar and most other calendar cards show the HTML tags as plain text.

Recipes are fetched for meals planned from two weeks ago onward, and only re-fetched when they change in Paprika.

### Recipe library (services)

Three read-only actions let a dashboard or script browse your whole recipe library. Each returns data (call them with `response_variable`, or from **Developer tools → Actions** with "Return response") and changes nothing in Paprika. Any Home Assistant user can call them.

- `paprika.list_recipes`: recipes sorted by name, with optional `query` (name or ingredient, any case), `category` (name or uid), `min_rating`, `limit` (default 50, at most 200) and `offset`. Returns `total` and a page of `recipes`, each with `uid`, `name`, `categories`, `rating`, prep/cook/total time, `servings`, `photo` and `planned_on` (the next date it's on the meal plan, or `null`).
- `paprika.get_recipe`: one recipe by `uid`, with `description`, `notes`, `source`, `source_url`, and `ingredients` and `directions` split into section headers and lines. Each direction step has `timers`: durations found in the text ("10 minutes", "1½ hrs", "25–30 min" counts as 30), with their character offsets. Timers are a best guess from the wording.
- `paprika.list_categories`: `categories`, each with `uid`, `name`, `parent_uid` and how many recipes are in it.

```yaml
action: paprika.list_recipes
data:
  query: lentil
  limit: 20
response_variable: result
```

Trashed recipes are left out everywhere. All text is plain text (any HTML in a recipe is reduced to its text), so escape it when you display it.

The library syncs in the background: Home Assistant starts as usual, and `list_recipes` returns `syncing: true` with what it has so far until the first sync finishes. A large library takes a few minutes the first time. After that, the library is saved, and only recipes that changed in Paprika are fetched again, when the 15-minute poll sees a change.

**Photos** are downloaded once, resized to at most 1024 px, and kept in `<config>/paprika_photos/` (not under `www`, so they aren't public). The `photo` field is a signed link to `/api/paprika/photo/<uid>` that works in a plain `<img>` tag for 24 hours; call the action again for a fresh one. Without the signature, or a logged-in session, the photo is refused. Recipes without a photo have `photo: null`.

### Grocery Lists

The integration exposes each grocery list from your Paprika account as a 'todo list' entity in Home Assistant. 

**Note:** Due to how Paprika's API works, deleting an item marks it purchased in the paprika app.

## Installing

The integration is available in [HACS](https://hacs.xyz). After you've installed HACS, simply:

1. Go to HACS, search for 'paprika', and install the extension. Restart Home Assistant. Alternatively, you can click this link to go straight there: [![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=rbrunt&repository=paprika-ha)

2. Under "Devices and Service", set up "Paprika", enter your username and password, and you're done!


## Developing

See [DEVELOPING](./DEVELOPING.md) for notes on developing the integration.
