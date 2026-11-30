"""Pretend Shopify stores for the tests: answer the program's queries from plain data and record every change."""
import re


def page(nodes):
    return {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}


class FakeShop:
    def __init__(self, label, data=None):
        self.label, self.domain = label, f"{label.lower().replace(' ', '')}.myshopify.com"
        self.data = {"products": [], "files": [], "blogs": [], "articles": {}, "variants": [], "locations": [],
                     "metaobjects": {}, "definitions": set(), **(data or {})}
        self.calls = []  # (mutation name, variables)
        self.stale = set()  # inventory item ids whose next write is refused as stale

    def mutations(self, name):
        return [v for n, v in self.calls if n == name]

    def gql(self, query, variables=None):
        v = variables or {}
        m = re.match(r"\s*mutation[^{]*\{\s*(\w+)", query)
        if m:
            return {m.group(1): self.mutate(m.group(1), v)}
        q = re.sub(r"\s+", " ", query)
        d = self.data
        if "files(first" in q:
            return {"files": page(d["files"])}
        if "collection(id:" in q:
            return {"collection": {"products": page([{"handle": h} for h in d.get("members", {}).get(v["id"], [])])}}
        if "products(first" in q:
            return {"products": page(d["products"])}
        if "node(id:" in q and "... on Product" in q:
            return {"node": next((p for p in d["products"] if p["id"] == v["id"]), None)}
        if "product(id:" in q and "media(first: 100)" in q:
            p = next(p for p in d["products"] if p["id"] == v["id"])
            return {"product": {"media": {"nodes": [{"id": m["id"], "status": "READY"} for m in p["media"]["nodes"]]}}}
        if "publications(" in q:
            return {"publications": {"nodes": [{"id": "pub1", "name": "Online Store"}]}}
        if "blogs(first" in q:
            return {"blogs": page(d["blogs"])}
        if "blog(id:" in q:
            return {"blog": {"articles": page(d["articles"].get(v["id"], []))}}
        if "locations(" in q:
            return {"locations": {"nodes": d["locations"]}}
        if "productVariants(first" in q:
            return {"productVariants": page(d["variants"])}
        if "metaobjectDefinitionByType" in q:
            return {"metaobjectDefinitionByType": {"id": "def"} if v["t"] in d["definitions"] else None}
        if "metaobjects(type" in q:
            return {"metaobjects": page([{"handle": h, "field": {"value": val}} for h, val in sorted(d["metaobjects"].items())])}
        if "metaobjectByHandle" in q:
            return {"metaobjectByHandle": {"id": "x"} if v["h"]["handle"] in d["metaobjects"] else None}
        if "nodes(ids:" in q:
            return {"nodes": [{"id": i, "fileStatus": "READY"} for i in v["ids"]]}
        if "job(id:" in q:
            return {"job": {"id": v["id"], "done": True}}
        for field in ("pages", "collections", "menus", "urlRedirects", "metaobjectDefinitions", "metafieldDefinitions", "blogs"):
            if f"{field}(" in q:
                return {field: page(d.get(field, []))}
        if "collection(id:" in q:
            return {"collection": {"products": page([{"handle": h} for h in d.get("members", {}).get(v["id"], [])])}}
        if "metaobjects(" in q:
            return {"metaobjects": page([])}
        raise AssertionError(f"{self.label}: unexpected query {q[:120]}")

    def mutate(self, name, v):
        self.calls.append((name, v))
        ok = {"userErrors": []}
        if name == "productSet" and v.get("id"):
            prod = next(x for x in self.data["products"] if x["id"] == v["id"])
            prod["options"] = [{"id": f"o{i}", "name": o["name"], "position": o["position"], "optionValues": [{"id": f"v{i}{j}", "name": x["name"]} for j, x in enumerate(o["values"])]} for i, o in enumerate(v["p"]["productOptions"])]
            prod["variants"]["nodes"] = [{"id": x.get("id") or f"set{i}", "title": " / ".join(o["name"] for o in x["optionValues"]), "sku": x["inventoryItem"].get("sku"), "barcode": None,
                                          "inventoryPolicy": x["inventoryPolicy"], "price": x["price"], "selectedOptions": [{"name": o["optionName"], "value": o["name"]} for o in x["optionValues"]],
                                          "inventoryItem": {"tracked": x["inventoryItem"]["tracked"], "measurement": {"weight": (x["inventoryItem"].get("measurement") or {}).get("weight")}}, "media": {"nodes": []}}
                                         for i, x in enumerate(v["p"]["variants"])]
            return {**ok, "product": {"id": v["id"]}}
        if name == "productSet":
            new = {"id": "gid://shopify/Product/new", "handle": v["p"]["handle"], "title": v["p"]["title"], "descriptionHtml": v["p"]["descriptionHtml"],
                   "vendor": v["p"]["vendor"], "productType": v["p"]["productType"], "tags": v["p"]["tags"], "status": "DRAFT",
                   "templateSuffix": v["p"]["templateSuffix"], "seo": v["p"]["seo"],
                   "options": [{"id": f"opt{i}", "name": o["name"], "position": o["position"], "optionValues": [{"id": f"ov{i}{j}", "name": x["name"]} for j, x in enumerate(o["values"])]} for i, o in enumerate(v["p"]["productOptions"])],
                   "media": {"nodes": []}, "metafields": {"nodes": []},
                   "variants": {"nodes": [{"id": f"nv{i}", "title": " / ".join(o["name"] for o in x["optionValues"]), "sku": x["inventoryItem"].get("sku"), "barcode": None,
                                           "inventoryPolicy": x["inventoryPolicy"], "price": x["price"], "selectedOptions": [{"name": o["optionName"], "value": o["name"]} for o in x["optionValues"]],
                                           "inventoryItem": {"tracked": x["inventoryItem"]["tracked"], "measurement": {"weight": (x["inventoryItem"].get("measurement") or {}).get("weight")}},
                                           "media": {"nodes": []}} for i, x in enumerate(v["p"]["variants"])]}}
            self.data["products"].append(new)
            return {**ok, "product": {"id": new["id"]}}
        if name == "productVariantsBulkCreate":
            return {**ok, "productVariants": [{"id": f"created{i}", "selectedOptions": [{"name": o["optionName"], "value": o["name"]} for o in x["optionValues"]]} for i, x in enumerate(v["v"])]}
        if name == "productReorderMedia":
            return {"job": {"id": "j", "done": True}, "mediaUserErrors": []}
        if name == "inventorySetQuantities":
            stale = [q for q in v["i"]["quantities"] if q["inventoryItemId"] in self.stale]
            if stale:
                if len(v["i"]["quantities"]) == 1:
                    self.stale.discard(stale[0]["inventoryItemId"])
                return {"userErrors": [{"field": None, "message": "stale", "code": "CHANGE_FROM_QUANTITY_STALE"}]}
            for q in v["i"]["quantities"]:
                for var in self.data["variants"]:
                    if var["inventoryItem"]["id"] == q["inventoryItemId"]:
                        var["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] = q["quantity"]
            return {**ok, "inventoryAdjustmentGroup": {"id": "g"}}
        if name == "metaobjectDefinitionCreate":
            self.data["definitions"].add(v["d"]["type"])
            return {**ok, "metaobjectDefinition": {"id": "def"}}
        if name == "metaobjectUpsert":
            self.data["metaobjects"][v["h"]["handle"]] = v["m"]["fields"][0]["value"]
            return {**ok, "metaobject": {"id": "x"}}
        if name == "fileDelete":
            return {**ok, "deletedFileIds": v["ids"]}
        return ok


def product(pid, handle, media=(), variants=(), options=None, **extra):
    """A product with media ids, variants as dicts (id, title, sku, options {name: value}, media id, price)."""
    opts = options or {}
    return {"id": f"gid://shopify/Product/{pid}", "handle": handle, "title": extra.get("title", handle.title()), "descriptionHtml": extra.get("descriptionHtml", "<p>Text</p>"),
            "vendor": "LC", "productType": "Abaya", "tags": extra.get("tags", ["abaya"]), "status": extra.get("status", "ACTIVE"), "templateSuffix": "",
            "seo": {"title": None, "description": None},
            "options": [{"id": f"{pid}-o{i}", "name": n, "position": i + 1, "optionValues": [{"id": f"{pid}-{n}-{x}", "name": x} for x in vals]} for i, (n, vals) in enumerate(opts.items())],
            "media": {"nodes": [{"id": m} for m in media]},
            "variants": {"nodes": [{"id": var["id"], "title": " / ".join(var["options"].values()), "sku": var.get("sku"), "barcode": None, "inventoryPolicy": "DENY",
                                    "price": var.get("price", "100.00"), "selectedOptions": [{"name": k, "value": x} for k, x in var["options"].items()],
                                    "inventoryItem": {"tracked": True, "measurement": {"weight": {"unit": "GRAMS", "value": 700}}},
                                    "media": {"nodes": [{"id": var["media"]}] if var.get("media") else []}} for var in variants]},
            "metafields": {"nodes": extra.get("metafields", [])}}


def image(fid, name):
    return {"id": fid, "alt": "", "image": {"url": f"https://cdn.shopify.com/s/files/1/{name}?v=1"}}
