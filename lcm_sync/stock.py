"""Two-way stock: a sale (or a stock change) in either store reaches the other store.

Variants are matched by product and colour/size (the product's handle and the variant's name, ignoring capitals and
hyphens): most variants have no SKU, and the content sync keeps the names the same in both stores. For every variant
the program remembers, between runs, the shared stock it last set and the
number it last saw in each store. Each run:

    change in the main store  = main store now - main store last time
    change in LCM Pak         = LCM Pak now    - LCM Pak last time
    new stock                 = shared stock last time + both changes      (never below 0)

and sets both stores to the new stock. So a sale in each store between two runs is counted once each.

The very first time a SKU is seen, the main store's number is taken as the true stock and LCM Pak is set to it.

Each write says "change it only if it is still X": if a sale happens between reading and writing, Shopify refuses that
one write, nothing is lost, and the next run counts that sale.

The memory is kept in LCM Pak itself (Content > Metaobjects > "LCM sync state"); please do not edit it.
"""
import json
import os
import time

from .content import norm

from .shopify import check, paged

STATE_TYPE = "lcm_sync_state"
CHUNK = 40_000  # characters per state entry

VARIANTS_QUERY = """query($first: Int!, $after: String, $loc: ID!) { productVariants(first: $first, after: $after) {
  pageInfo { hasNextPage endCursor }
  nodes { sku title product { handle status } inventoryItem { id tracked inventoryLevel(locationId: $loc) { quantities(names: ["available"]) { name quantity } } } } } }"""


class StockSync:
    def __init__(self, main, pak, report, apply=False, log=print, run_id=None):
        self.main, self.pak, self.report, self.apply, self.log = main, pak, report, apply, log
        self.run_id = run_id or str(int(time.time()))

    def note(self, what, name, result, detail=""):
        self.report.add(what, name, result, detail)

    # ---------------- where the stock is kept ----------------
    def location(self, shop, wanted_name):
        locations = [l for l in shop.gql("{ locations(first: 50) { nodes { id name isActive fulfillsOnlineOrders } } }")["locations"]["nodes"] if l["isActive"]]
        if wanted_name:
            found = [l for l in locations if l["name"].strip().casefold() == wanted_name.strip().casefold()]
            if not found:
                raise SystemExit(f"{shop.label} store has no active location named {wanted_name!r}. Its locations: {', '.join(l['name'] for l in locations)}")
            return found[0]
        online = [l for l in locations if l["fulfillsOnlineOrders"]]
        if len(online) == 1:
            return online[0]
        if len(locations) == 1:
            return locations[0]
        raise SystemExit(f"{shop.label} store has several locations ({', '.join(l['name'] for l in locations)}). "
                         f"Say which one holds the stock: add a GitHub variable {'MAIN' if shop is self.main else 'PAK'}_LOCATION with its name.")

    def levels(self, shop, location):
        """{product handle|variant name: (inventory item id, available, readable name)} for tracked variants."""
        found, dupes = {}, set()
        for v in paged(shop, VARIANTS_QUERY, "productVariants", {"loc": location["id"]}, size=100):
            name = f"{v['product']['handle']} / {v['title']}"
            sku = f"{v['product']['handle']}|{norm(v['title'])}"
            item = v["inventoryItem"]
            if not item.get("tracked"):
                continue
            level = item.get("inventoryLevel")
            if not level:
                self.note("Stock", sku, "Problem", f"{name}: not stocked at {location['name']} in the {shop.label} store")
                continue
            available = next((q["quantity"] for q in level["quantities"] if q["name"] == "available"), 0)
            if sku in found:
                dupes.add(sku)
            found[sku] = (item["id"], available, name)
        for sku in dupes:
            self.note("Stock", sku, "Problem", f"two variants with the same name in the {shop.label} store: not synced")
            found.pop(sku, None)
        return found

    # ---------------- memory between runs (kept in LCM Pak) ----------------
    def load_state(self):
        exists = self.pak.gql("query($t: String!) { metaobjectDefinitionByType(type: $t) { id } }", {"t": STATE_TYPE})["metaobjectDefinitionByType"]
        if not exists:
            return {}
        parts = []
        for entry in paged(self.pak, "query($t: String!, $first: Int!, $after: String) { metaobjects(type: $t, first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { handle field(key: \"data\") { value } } } }", "metaobjects", {"t": STATE_TYPE}):
            if entry["handle"].startswith("stock-"):
                parts.append((int(entry["handle"].split("-")[1]), (entry.get("field") or {}).get("value") or ""))
        text = "".join(v for _, v in sorted(parts))
        return json.loads(text) if text else {}

    def save_state(self, state):
        exists = self.pak.gql("query($t: String!) { metaobjectDefinitionByType(type: $t) { id } }", {"t": STATE_TYPE})["metaobjectDefinitionByType"]
        if not exists:
            check(self.pak.gql("mutation($d: MetaobjectDefinitionCreateInput!) { metaobjectDefinitionCreate(definition: $d) { metaobjectDefinition { id } userErrors { field message } } }", {"d": {
                "type": STATE_TYPE, "name": "LCM sync state", "description": "Used by the stock sync between the two stores. Please do not edit or delete.",
                "fieldDefinitions": [{"key": "data", "name": "Data", "type": "multi_line_text_field"}]}})["metaobjectDefinitionCreate"], "state definition")
        text = json.dumps(state, separators=(",", ":"), sort_keys=True)
        chunks = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
        for n, chunk in enumerate(chunks):
            check(self.pak.gql("mutation($h: MetaobjectHandleInput!, $m: MetaobjectUpsertInput!) { metaobjectUpsert(handle: $h, metaobject: $m) { metaobject { id } userErrors { field message } } }",
                               {"h": {"type": STATE_TYPE, "handle": f"stock-{n}"}, "m": {"fields": [{"key": "data", "value": chunk}]}})["metaobjectUpsert"], "state")
        # an older, longer memory left more parts: empty them
        n = len(chunks)
        while True:
            old = self.pak.gql("query($h: MetaobjectHandleInput!) { metaobjectByHandle(handle: $h) { id } }", {"h": {"type": STATE_TYPE, "handle": f"stock-{n}"}})["metaobjectByHandle"]
            if not old:
                break
            check(self.pak.gql("mutation($h: MetaobjectHandleInput!, $m: MetaobjectUpsertInput!) { metaobjectUpsert(handle: $h, metaobject: $m) { metaobject { id } userErrors { field message } } }",
                               {"h": {"type": STATE_TYPE, "handle": f"stock-{n}"}, "m": {"fields": [{"key": "data", "value": ""}]}})["metaobjectUpsert"], "state")
            n += 1

    # ---------------- writing ----------------
    def set_quantities(self, shop, location, items):
        """items: [(sku, inventory item id, new quantity, quantity we read)]. Returns the SKUs that were set."""
        mutation = """mutation($i: InventorySetQuantitiesInput!) { inventorySetQuantities(input: $i) {
          inventoryAdjustmentGroup { id } userErrors { field message code } } }"""

        def send(batch):
            return shop.gql(mutation, {"i": {"name": "available", "reason": "correction", "referenceDocumentUri": f"lcm-sync://stock/{self.run_id}",
                                             "quantities": [{"inventoryItemId": iid, "locationId": location["id"], "quantity": new, "changeFromQuantity": old}
                                                            for _, iid, new, old in batch]}})["inventorySetQuantities"]["userErrors"]

        done = set()
        for i in range(0, len(items), 100):
            batch = items[i:i + 100]
            errors = send(batch)
            if not errors:
                done.update(sku for sku, *_ in batch)
                continue
            for one in batch:  # something in the group changed meanwhile: one by one
                if len(batch) > 1:
                    errors = send([one])
                if not errors:
                    done.add(one[0])
                elif any(e.get("code") == "CHANGE_FROM_QUANTITY_STALE" for e in errors):
                    self.note("Stock", one[0], "Skipped", f"{shop.label}: changed while syncing (a sale?), it is counted next run")
                else:
                    self.note("Stock", one[0], "Failed", f"{shop.label}: " + "; ".join(e["message"] for e in errors))
        return done

    # ---------------- one run ----------------
    def run(self):
        main_loc = self.location(self.main, os.environ.get("MAIN_LOCATION"))
        pak_loc = self.location(self.pak, os.environ.get("PAK_LOCATION"))
        self.log(f"Stock locations: International = {main_loc['name']}, LCM Pak = {pak_loc['name']}")
        main = self.levels(self.main, main_loc)
        pak = self.levels(self.pak, pak_loc)
        state = self.load_state()
        new_state, to_main, to_pak, plan = {}, [], [], {}
        for sku in sorted(set(main) | set(pak)):
            if sku not in pak:
                self.note("Stock", sku, "Only in International", main[sku][2])
                continue
            if sku not in main:
                self.note("Stock", sku, "Only in LCM Pak", pak[sku][2])
                continue
            main_id, a, name = main[sku]
            pak_id, b, _ = pak[sku]
            before = state.get(sku)
            if before is None:
                total, why = max(a, 0), "first sync: the International store's stock is used"
            else:
                shared, last_main, last_pak = before
                total = shared + (a - last_main) + (b - last_pak)
                why = f"International {a - last_main:+d}, LCM Pak {b - last_pak:+d} since last run"
                if total < 0:
                    self.note("Stock", sku, "Oversold", f"{name}: {-total} more sold than in stock; set to 0")
                    total = 0
            plan[sku] = (total, a, b)
            if a != total:
                to_main.append((sku, main_id, total, a))
            if b != total:
                to_pak.append((sku, pak_id, total, b))
            if a != total or b != total:
                self.note("Stock", sku, "Set" if self.apply else "Would set", f"{name}: International {a} -> {total}, LCM Pak {b} -> {total} ({why})")
        if not self.apply:
            self.log(f"{len(plan)} SKUs in both stores; {len(to_main)} would change in International, {len(to_pak)} in LCM Pak")
            return plan
        main_done = self.set_quantities(self.main, main_loc, to_main)
        pak_done = self.set_quantities(self.pak, pak_loc, to_pak)
        main_needed = {s for s, *_ in to_main}
        pak_needed = {s for s, *_ in to_pak}
        for sku, (total, a, b) in plan.items():
            # A store's "last seen" becomes the new stock only if it was set (or already right); otherwise it stays at
            # what was read, so a change that came in meanwhile is counted next run.
            seen_main = total if (sku not in main_needed or sku in main_done) else a
            seen_pak = total if (sku not in pak_needed or sku in pak_done) else b
            new_state[sku] = [total, seen_main, seen_pak]
        self.save_state(new_state)
        self.log(f"{len(plan)} SKUs in both stores; set {len(main_done)} in International, {len(pak_done)} in LCM Pak")
        return plan
