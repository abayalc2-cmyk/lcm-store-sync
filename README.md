# LCM store sync

Keeps **LCM Pak** (the Pakistan store) in step with the **International store** (the main store). It runs on GitHub, so no
computer needs to stay on.

| Workflow | When | What |
|---|---|---|
| **Sync content to LCM Pak** | Every night at 00:00 Pakistan time, and whenever you click *Run workflow* | Copies the main store's changes into LCM Pak (below). The main store is only read. |
| **Sync stock (both stores)** | Every 10 minutes (once switched on), or by hand | Two-way stock: a sale or stock change in either store reaches the other. The only thing that goes from LCM Pak to the main store. |

Every run first works in **test** mode if you choose it: it lists every change and changes nothing. Each run's page shows a
summary, and the full list is in the **report** file at the bottom of the run's page.

## What the content sync does in LCM Pak

- **Images**: each product gets the same images as in the main store, in the same order, with each colour showing the
  same image. Images taken off a product are deleted from LCM Pak's Files only if the main store no longer has that file and
  no other LCM Pak product uses it.
- **Products**: title, description, type, vendor, tags, SEO, template and fields (metafields) are updated. Colour and size
  names get the main store's exact spelling (e.g. `black` -> `Black`); sizes or colours missing in LCM Pak are added at
  that product's current LCM Pak price. SKU, barcode and weight are copied.
- **New products** (only in the main store) are created as **Draft** with price **0**. Set the PKR price, then make
  the product Active yourself.
- **Collections, pages, blogs and articles, menus, URL redirects, files, metaobjects and field definitions** are created
  or updated to match.
- **Never changed**: prices, a product's status (Active / Draft), orders, customers, apps, store settings, the theme.
- **Never deleted**: products, variants, collections, pages or articles that are only in LCM Pak. They are listed in the
  report as "Only in LCM Pak".

## How the stock sync works

Variants are matched by **product and colour/size** (same product handle and variant name; capitals and hyphens do not
count). The content sync keeps those names the same in both stores, so run it after adding or renaming variants. Every run it works out how much the stock changed
in each store since the last run and applies both changes to both stores, so a sale in each store is counted once. The
first time, the main store's stock is taken as correct and LCM Pak is set to it. Each write is "set it only if it is still
X", so a sale that happens while it runs is never overwritten; it is counted in the next run. Its memory between runs is
kept in LCM Pak under Content > Metaobjects > "LCM sync state" (please do not edit it).

## Setting it up (once)

### 1. Shopify app permissions

Both stores already have an app (the one used for copying). Add stock permissions to **both** apps:
Shopify Dev Dashboard > the app > **Versions** > *Create a version* > in **Access scopes** add
`read_inventory, write_inventory, read_locations` (keep the ones already there) > **Release**. Then in each store's admin
open the app and approve the update.

The main store's app also needs (it already has them): `read_products, read_files, read_content, read_online_store_navigation, read_metaobjects, read_metaobject_definitions`.
LCM Pak's app also needs (it already has them): `write_products, write_files, write_content, write_online_store_navigation, write_metaobjects, write_metaobject_definitions, write_publications`.

### 2. GitHub secrets

This repository > **Settings** > **Secrets and variables** > **Actions** > **New repository secret**, one for each:

| Name | Value |
|---|---|
| `MAIN_SHOPIFY_STORE` | the International store's `.myshopify.com` address |
| `MAIN_SHOPIFY_CLIENT_ID` | the International store app's Client ID |
| `MAIN_SHOPIFY_CLIENT_SECRET` | the International store app's Client secret |
| `PAK_SHOPIFY_STORE` | LCM Pak's `.myshopify.com` address |
| `PAK_SHOPIFY_CLIENT_ID` | LCM Pak app's Client ID |
| `PAK_SHOPIFY_CLIENT_SECRET` | LCM Pak app's Client secret |

The Client ID and secret are in the Dev Dashboard > the app > **Settings**. Never put them in a file or a message.

### 3. First runs

1. **Actions** > **Sync content to LCM Pak** > *Run workflow* > mode **test**. Read the summary and the report.
2. Run it again with mode **apply**.
3. **Actions** > **Sync stock (both stores)** > *Run workflow* > mode **test**. Check that the variants are matched (the
   report lists variants that are only in one store).
4. Run it with mode **apply** once.
5. Switch on the automatic stock sync: **Settings** > **Secrets and variables** > **Actions** > **Variables** >
   *New repository variable* `STOCK_SYNC` = `on`. To pause it, set it to `off`.

If a store has more than one active location, add a variable `MAIN_LOCATION` or `PAK_LOCATION` with the name of the
location that holds the stock (the run tells you if this is needed).

## Nightly content sync

Every night at 00:00 Pakistan time the content sync runs on its own and makes the changes. To pause it, add the
repository variable `CONTENT_SYNC` = `off`. Products whose variants differ between the stores are only reported at night;
add the variable `CONTENT_REPLACE_VARIANTS` = `yes` to let the nightly run replace them as well (LCM Pak's old variants of
those products are deleted). You can still run it by hand any time.

## Good to know

- GitHub may start a scheduled run a few minutes late when it is busy.
- In a public repository GitHub pauses scheduled runs after 60 days without any change to the repository; the Actions
  page then shows a button to switch it back on.
- The content sync can take a while the first time (many images). Later runs only change what differs.
- Running on a PC instead: copy `.env.example` to `.env`, fill it in, `pip install -r requirements.txt`, then
  `python sync_content.py` (test) or `python sync_content.py --apply`.
