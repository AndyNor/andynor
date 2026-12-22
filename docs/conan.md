# Conan Exiles merchant — historical design

This note records how the old `conan` Django app worked, so it can be rebuilt. The app, URLs, Swagger UI, and nginx `/conangui` alias were removed in April 2026 (`97bc634`). Last complete source is still in git at the parent of that commit.

The leftover item/recipe/order rows are still in local SQLite. A compiled Vue SPA also remains on disk under `static/conangui/` (gitignored, not served).

## Purpose

A price book and order calculator for Conan Exiles on the Brutal Sun server, used by the Artisans League merchant.

- Catalogue every resource and crafted item.
- Give harvested/bought materials a stack price in silver.
- Define one preferred recipe per crafted item.
- Recursively explode recipes into base materials and sum the cost.
- Bundle items into **orders** (clan commissions / shop listings) with a payout, and compare that to calculated material cost.

Django admin and a small HTML UI were the original editors. A later Vue 3 SPA (`merchant`, served at `/conangui/`) consumed the JSON APIs as the day-to-day client.

## High-level flow

```text
Register items (admin or Vue admin)
    -> optional recipe + recipe parts
        -> Item.breakdown() walks to leaf materials
        -> Item.calculated_price() = sum(leaf unit price * amount)

Orders
    -> OrderPart rows (item + amount)
        -> Order.cost() = sum(item.calculated_price() * amount)
        -> compare with Order.payout_silver

Clients
    Django HTML   /conan/            list + details + orders
    Django admin  /admin/conan/...   create / edit (then /return/)
    DRF CRUD      /conan/api/...     Vue writes
    JSON views    /conan/apiview/... Vue reads with precomputed prices
    Vue SPA       /conangui/         orders, warehouse, admin
```

## Modelling rules (from the original comments)

These constraints were deliberate simplifications of the game:

| Rule | Why |
|---|---|
| One recipe per item (`OneToOneField`) | Multiple valid recipes exist in-game. The app stored only the preferred one so there is a single price. |
| One output per recipe | Hide → leather + tar was modelled as two recipes that both consume hide, not as a multi-output craft. |
| `output_factor` | Some crafts yield more than one result (example: legendary weapon repair kit yields 5). Ingredient amounts are divided by this factor. |
| `stack_price_silver == 0` | Do not treat as “free”. Walk the recipe tree and price from leaves. A leaf with price 0 really is unpriced. |
| Stack vs unit | `stacksize` is the in-game stack. Unit price is `stack_price_silver / stacksize`. |

Usage as documented in the model: register items; anything not harvested (or looted) needs a recipe; then add recipe parts.

## Data model

No foreign key to `auth_user`. The catalogue was shared, not per-user.

```text
ItemTypeChoice 1---* Item 1---1 Recipe 1---* RecipePart *---1 Item
                     Item 1---* OrderPart *---1 Order
```

### `ItemTypeChoice`

Category for grouping and (intended) colouring.

| Field | Role |
|---|---|
| `name` | e.g. T1 Material, High end material, Atlantean Armor |
| `important` | GUI flag; T1 / fuel / food were typically not important |
| `color` | unused in leftover data |

Leftover categories: Weapon or shield, Armor, T1 Material, High end material, Tool or kit, Fuel, Atlantean Armor/tool/Weapon, Argentium Tool/Weapon/Armor, Mystic item, Food and healing, Crafting station, Transmution, plus a dummy “New 2”.

### `Item`

Any resource or finished product.

| Field | Role |
|---|---|
| `name` | Unique in practice, not constrained |
| `itemtype` | `PROTECT` FK to `ItemTypeChoice` |
| `stack_price_silver` | Decimal(10, 2), default 0. Price of a **full stack** |
| `stacksize` | In-game stack size (1, 20, 100, 500, 1000, …) |
| `properties` | Optional JSON text, e.g. `[{"name":"Crafted at","value":"Artisan smithy"}]` |

Important methods:

- `has_recipe()` — True only if a related `Recipe` exists **and** it has at least one part.
- `has_recipe_gui()` — True if a related `Recipe` exists, even with no parts (used to show “add ingredient”).
- `itemprice()` — `stack_price_silver / stacksize` (manual unit price).
- `parts(amount_needed=1)` — one craft step: each ingredient with amount scaled by `amount_needed / output_factor`.
- `breakdown()` — BFS over `parts()` until only leaves remain; merge duplicate leaves; sort by name.
- `calculated_price()` — `sum(leaf.price * leaf.amount)` from `breakdown()`.
- `usedin()` — `RecipePart` rows that consume this item (reverse lookup for “used in”).
- `stackprice()` — `calculated_price() * stacksize`.
- `save()` / recipe saves clear an `lru_cache` on `breakdown` and `calculated_price`. Caching on `parts()` was disabled because it produced wrong totals.

### `Recipe`

| Field | Role |
|---|---|
| `item` | The crafted output (`CASCADE` if the item is deleted) |
| `output_factor` | Yield per craft, default 1 |
| `recipe_comment` | Optional note (verbose name in admin was wrongly “Item type choice”) |

### `RecipePart`

One ingredient line: `recipe`, `item` (`PROTECT`), `amount`.

### `Order` / `OrderPart`

A named bundle for sale.

| Field | Role |
|---|---|
| `Order.recipe_comment` | Description, e.g. `Artisan: Material Love` |
| `Order.payout_silver` | What the customer pays (integer silver) |
| `Order.cost()` | Sum of calculated material cost for all parts |
| `OrderPart.item` | Nullable `PROTECT` FK |
| `OrderPart.amount` | How many of that item |

Example leftover order: 1000 Leather + 300 Silk + 500 Thick Leather, payout 450 silver.

## Price algorithm

Worked example from leftover data: **Exotic Tanning Agent**, `output_factor=5`, ingredients 1 Dragon Brain Mush + 7 Firestone Dust + 7 Gold Dust.

For one tanning agent, amounts become `1/5`, `7/5`, `7/5` of those leaves (or further exploded if any ingredient itself has a recipe). Unit cost of a leaf is its stack price divided by stack size. The item price is the sum.

Intended leaf rule: if `stack_price_silver` is set, use it; otherwise keep walking. Crafted intermediates should usually have price 0 and a recipe.

Traps in the old code, worth not copying blindly:

- `parts()` applied `output_factor` to leaf **price** as well as amount in one branch, which can double-count the factor.
- `lru_cache` on model methods is per Python object identity, so it barely helped across requests and was easy to stale.
- Cycles in recipes (A needs B needs A) would loop forever; the graph was assumed to be a DAG.
- HTML list pages called `calculated_price()` per row, so `/conan/` was expensive with ~250 items.

## Django HTML UI

Mounted at `/conan/`. Pages hid the site nav and search bar. They were **not** `@login_required`; anyone could read. Writes went through Django admin.

| URL name | Path | Page |
|---|---|---|
| `app_conan` | `/conan/` | Sortable table of all items: type, has recipe, unit price, stack cost |
| `item_details` | `/conan/details/<pk>/` | Type, unit cost, stack size, recipe lines, full material breakdown, “used in” |
| `orders` | `/conan/orders/` | Orders with calculated cost vs payout and part list |

Create/edit links opened admin (`/admin/conan/item/add/` etc.). After save, admin `response_add` / `response_change` redirected back to the item or to `/return/` (session set by `set_redirect_session`). Recipe parts used admin querystring presets such as `?recipe=<id>` and `?item=<id>`.

`conan_orders.html` was an empty leftover; live orders used `orders.html`.

## JSON APIs

Two layers. The Vue GUI used both.

Default DRF permission was `DjangoModelPermissionsOrAnonReadOnly`: anonymous GET, writes required the `conan` user’s model permissions.

### Computed views (`/conan/apiview/…`)

Custom `JsonResponse` helpers. These run `calculated_price()` / `breakdown()` on the server.

| Method | Path | Body |
|---|---|---|
| GET | `/conan/apiview/item/` | All items: id, type, name, unit price, stack size, stack cost |
| GET | `/conan/apiview/item/<pk>/` | Recipe step, output factor, full breakdown, `used_in` |
| GET | `/conan/apiview/order/` | All orders: description, payout, material cost |
| GET | `/conan/apiview/order/<pk>/` | Parts with per-line and total silver |

Decimals were encoded as floats.

### DRF routers (`/conan/api/`)

`ModelViewSet` CRUD, browsable API login at `/conan/api/api-auth/`.

| Resource | Path | Serializer fields |
|---|---|---|
| item | `/conan/api/item/` | id, name, stack_price_silver, stacksize, itemtype, itemtype_str, properties, related_recipe |
| recipe | `/conan/api/recipe/` | id, item, output_factor, recipe_comment |
| recipepart | `/conan/api/recipepart/` | id, recipe, item, amount |
| itemtypechoice | `/conan/api/itemtypechoice/` | id, name, important, color |
| order | `/conan/api/order/` | id, recipe_comment, payout_silver |
| orderpart | `/conan/api/orderpart/` | id, order, item, amount |

`related_recipe` was `[recipe.id]` or `null`. These endpoints did **not** include calculated prices; the Vue client used `apiview` for that.

Swagger/ReDoc (`drf-yasg`) was public at `/conan/swagger/` and `/conan/redoc/`, title “Conan API's”. Package removed with the app.

## Vue GUI (`merchant`)

Separate Vue 3 + Vue Router + Tailwind app, history base `/conangui/`. Nginx aliased that path to `static/conangui`. Source lived outside this repo (`…/ArtisansLeague/ConanExiles/merchant`). Only the webpack build is left locally.

| Route | Screen |
|---|---|
| `/conangui/` | Orders list (`OrderList`) |
| `/conangui/warehouse` | Searchable item catalogue (`ItemList`) |
| `/conangui/admin` | Edit items and item types |

Money labels converted stored silver into gold.silver.bronze (1 gold = 100 silver, 1 silver = 100 bronze).

Writes used `fetch` with CSRF and HTTP Basic as Django user `conan`. The password was **hardcoded in the compiled JS**. A remake should not do that: session, token, or a server-side proxy instead.

Reads used `https://andynor.net/conan/apiview/…` and `https://andynor.net/conan/api/…` as absolute production URLs, so the GUI did not work against local Django without a rebuild.

## Auth leftover

Django user `conan` (id 4): staff, not superuser, no profile, no groups. Permissions were only the 24 `conan.*` add/change/delete/view perms. HTML pages did not require login; this user existed so the Vue admin could POST/PUT/DELETE via DRF.

The account is unused by the live site. Item tables do not reference it, so the user can be deleted independently of the catalogue data.

## What still exists

In `db.sqlite3` (local = production per earlier check):

| Table | Rows (when documented) |
|---|---|
| `conan_itemtypechoice` | 17 |
| `conan_item` | 254 (87 with a stack price, 167 at 0) |
| `conan_recipe` | 173 |
| `conan_recipepart` | 452 |
| `conan_order` | 19 |
| `conan_orderpart` | 24 |

Also `django_migrations` rows `conan.0001_initial` … `0010_itemtypechoice_color`, plus content types and permissions.

On disk, not in git: `static/conangui/index.html` + `js/app.js` + `js/chunk-vendors.js`.

To recover the last Django source without restoring the app:

```text
git show 97bc634^:conan/models.py
git show 97bc634^:conan/views.py
git show 97bc634^:conan/urls.py
git show 97bc634^:conan/apiurls.py
git show 97bc634^:conan/serializers.py
git show 97bc634^:conan/admin.py
git show 97bc634^:conan/templates/conan.html
```

## Suggested shape for a remake

Keep the model: typed items, one preferred recipe, exploded leaf cost, orders as priced bundles.

1. Reuse the leftover tables if the Brutal Sun / Artisans League catalogue is still wanted; otherwise start empty and drop `conan_*`.
2. Compute breakdown on the server (or cache by item id with explicit invalidation). Guard against cycles.
3. Expose one API: list/detail with calculated price, plus CRUD. The split between `api` and `apiview` was accidental.
4. Put the UI in this repo (Django templates or a small SPA). If a SPA, use relative `/conan/…` URLs and real auth.
5. Do not hardcode Basic auth. Do not leave Swagger on `AllowAny` if writes exist.
6. Restore nginx `/conangui` only if the SPA stays a separate static build; otherwise serve it from Django.
7. CSP: a Vue app with inline webpack runtime will need `nonce` or hashed scripts, and `connect-src` if it calls a non-same-origin API.

Minimum worth keeping from the old domain model: `stacksize`, `stack_price_silver` on leaves, `output_factor`, single recipe per item, order payout vs calculated cost.
