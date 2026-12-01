"""Make LCM Pak's content match the International store (the main store). The main store is only read.

Matched by handle (products, collections, pages, blogs, articles, metaobjects), by file name (images, videos, files)
and by path (redirects). What it does in LCM Pak:
  - files: copies images, videos and files that LCM Pak does not have yet
  - products: updates title, description, type, vendor, tags, SEO, template and metafields; replaces the images so they
    are the same images in the same order with the same colour links; renames colour/size names to the exact spelling
    of the main store and adds missing variants. Never changes a price or the product's status (Active / Draft).
  - new products (only in the main store): created as Draft with price 0, ready for the PKR price
  - collections, pages, blogs and articles, menus, URL redirects, metaobjects: created or updated to match
It never deletes a product, page, article or collection: things that are only in LCM Pak are listed in the report.
Images taken off a product are deleted from LCM Pak's Files only when the main store no longer has that file at all
and no other LCM Pak product uses it.
"""
import json
import re
import time
from urllib.parse import unquote, urlparse

import requests

from .shopify import check, paged

METAFIELD_OWNERS = ("PRODUCT", "PRODUCTVARIANT", "COLLECTION", "PAGE", "ARTICLE", "BLOG")
SKIP_NAMESPACE = re.compile(r"^(shopify|app--|\$app|reviews$|lcm_sync$|mm-google-shopping$)")  # Shopify's own and app-owned fields
SKIP_PAGES = {"data-sharing-opt-out"}  # made by Shopify for each store (privacy)
REFS = {"file_reference": "file", "product_reference": "product", "collection_reference": "collection",
        "page_reference": "page", "metaobject_reference": "metaobject"}
PARTS = ("files", "definitions", "products", "collections", "pages", "blogs", "menus", "redirects")

PRODUCT_FIELDS = """id handle title descriptionHtml vendor productType tags status templateSuffix seo { title description }
    options { id name position optionValues { id name } }
    media(first: 60) { nodes { id } }
    variants(first: 80) { nodes { id title sku barcode inventoryPolicy price
      selectedOptions { name value }
      inventoryItem { tracked measurement { weight { unit value } } }
      media(first: 1) { nodes { id } } } }
    metafields(first: 40) { nodes { namespace key type value } }"""
PRODUCT_QUERY = "query($first: Int!, $after: String) { products(first: $first, after: $after, sortKey: ID) { pageInfo { hasNextPage endCursor } nodes { " + PRODUCT_FIELDS + " } } }"


def file_name(url):
    return unquote(urlparse(url or "").path.rsplit("/", 1)[-1])


SHOPIFY_COPY_SUFFIX = re.compile(r"_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?=\.[A-Za-z0-9]+$)")


IMAGE_EXTS = ("jpg", "jpeg", "png", "webp", "gif", "JPG", "JPEG", "PNG", "WEBP")


def base_name(name):
    """A file name without the "_<code>" Shopify adds when it saves a file under a taken name."""
    return SHOPIFY_COPY_SUFFIX.sub("", name or "")


def norm(text):
    """For matching names: capitals, spaces, hyphens and underscores do not count ("mustard-gold" = "Mustard Gold")."""
    return re.sub(r"[\s\-_]+", " ", str(text or "")).strip().casefold()


def vnorm(text):
    """Like norm, also ignoring a numbered copy that Shopify adds on import ("forest-green-1" = "Forest Green")."""
    return norm(re.sub(r"-\d+$", "", str(text or "").strip()))


def parsed(value):
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def same_html(a, b):
    return re.sub(r"\s+", " ", a or "").strip() == re.sub(r"\s+", " ", b or "").strip()


class ContentSync:
    def __init__(self, main, pak, report, apply=False, log=print, wait=time.sleep, replace_variants=False):
        self.main, self.pak, self.report, self.apply, self.log, self.wait = main, pak, report, apply, log, wait
        self.replace_variants = replace_variants
        self._maps = {}
        self._sources = {}
        self.detached = set()  # LCM Pak files taken off a product in this run

    def note(self, what, name, result, detail=""):
        self.report.add(what, name, result, detail)

    def did(self, done, would):
        return done if self.apply else would

    # ---------------- lookups ----------------
    def handles(self, shop, kind, refresh=False):
        """{id: handle} for product, collection, page, blog, metaobject ("type/handle")."""
        key = (shop.label, kind)
        if key in self._maps and not refresh:
            return self._maps[key]
        if kind == "metaobject":
            found = {}
            for d in paged(shop, "query($first: Int!, $after: String) { metaobjectDefinitions(first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { type } } }", "metaobjectDefinitions"):
                for n in paged(shop, "query($type: String!, $first: Int!, $after: String) { metaobjects(type: $type, first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { id handle } } }", "metaobjects", {"type": d["type"]}):
                    found[n["id"]] = f"{d['type']}/{n['handle']}"
        else:
            field = {"product": "products", "collection": "collections", "page": "pages", "blog": "blogs"}[kind]
            found = {n["id"]: n["handle"] for n in paged(shop, f"query($first: Int!, $after: String) {{ {field}(first: $first, after: $after) {{ pageInfo {{ hasNextPage endCursor }} nodes {{ id handle }} }} }}", field, size=250)}
        self._maps[key] = found
        return found

    def files(self, shop, refresh=False):
        """{file id: file name} for everything in Content > Files (product images are files too)."""
        key = (shop.label, "file")
        if key in self._maps and not refresh:
            return self._maps[key]
        query = """query($first: Int!, $after: String) { files(first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes {
          id alt
          ... on MediaImage { image { url } }
          ... on Video { filename originalSource { url } sources { url mimeType height } }
          ... on GenericFile { url } } } }"""
        found = {}
        for node in paged(shop, query, "files", size=100):
            if node.get("filename"):
                mp4 = sorted((v for v in node.get("sources") or [] if "mp4" in (v.get("mimeType") or "")), key=lambda v: v.get("height") or 0)
                url, name, kind = (mp4[-1]["url"] if mp4 else (node.get("originalSource") or {}).get("url")), node["filename"], "VIDEO"
            elif node.get("image"):
                url = node["image"]["url"]
                name, kind = file_name(url), "IMAGE"
            elif node.get("url"):
                url = node["url"]
                name, kind = file_name(url), "FILE"
            else:
                continue
            found[node["id"]] = name
            if shop is self.main:
                self._sources[node["id"]] = (url, kind, node.get("alt") or "")
        self._maps[key] = found
        return found

    def by_name(self, shop):
        key = (shop.label, "file-by-name", id(self.files(shop)))
        if key not in self._maps:
            names = {}
            for fid, name in self.files(shop).items():  # a file Shopify renamed counts under its original name too
                names.setdefault(base_name(name), fid)
                stem, dot, ext = base_name(name).rpartition(".")
                if dot and ext.lower() in IMAGE_EXTS:  # Shopify may save a PNG as JPG: same picture, other ending
                    for other in IMAGE_EXTS:
                        names.setdefault(f"{stem}.{other}", fid)
            names.update({name: fid for fid, name in self.files(shop).items()})
            self._maps[key] = names
        return self._maps[key]

    def same(self, kind, main_id):
        """LCM Pak's id for a main-store id: same handle (or same file name)."""
        if not main_id:
            return None
        if kind == "file":
            name = self.files(self.main).get(main_id)
            return self.by_name(self.pak).get(name) if name else None
        handle = self.handles(self.main, kind).get(main_id)
        if not handle:
            return None
        return {v: k for k, v in self.handles(self.pak, kind).items()}.get(handle)

    def would_copy(self, main_file_id):
        """Test mode: the file is not in LCM Pak yet but the files step would copy it."""
        return not self.apply and main_file_id in self.files(self.main) and self.files(self.main)[main_file_id] not in self.by_name(self.pak)

    def remap_value(self, kind, value):
        """A field value pointing at main-store items, pointing at the same items in LCM Pak (None if one is missing)."""
        base = kind.replace("list.", "")
        if base not in REFS or value in (None, ""):
            return value
        if kind.startswith("list."):
            ids = json.loads(value)
            if REFS[base] == "file":  # an image deleted from the main store's Files but still listed: left out
                ids = [v for v in ids if v in self.files(self.main)]
            mapped = [self.same(REFS[base], v) or (f"(to copy) {v}" if REFS[base] == "file" and self.would_copy(v) else None) for v in ids]
            return json.dumps(mapped) if mapped and all(mapped) else None
        found = self.same(REFS[base], value)
        if not found and REFS[base] == "file" and self.would_copy(value):
            return f"(to copy) {value}"
        return found

    def wanted_fields(self, fields):
        """[(namespace, key, type, value for LCM Pak)] and the names of fields whose items are not in LCM Pak."""
        out, missing = [], []
        for m in fields:
            if SKIP_NAMESPACE.match(m["namespace"]):
                continue
            value = self.remap_value(m["type"], m["value"])
            if value is None:
                missing.append(f"{m['namespace']}.{m['key']} ({self.why_missing(m)})")
            else:
                out.append((m["namespace"], m["key"], m["type"], value))
        return out, missing

    def why_missing(self, m):
        """Which items of a field are not in LCM Pak, by name (or id when the main store has no such file)."""
        base = m["type"].replace("list.", "")
        ids = json.loads(m["value"]) if m["type"].startswith("list.") else [m["value"]]
        out = []
        for i in ids:
            if self.same(REFS.get(base, ""), i) if base in REFS else True:
                continue
            name = self.files(self.main).get(i) if REFS.get(base) == "file" else self.handles(self.main, REFS.get(base, "product")).get(i)
            out.append(f"{name} not in LCM Pak" if name else f"{i} not found in the main store")
        return "; ".join(out[:5]) or "unknown"

    def set_fields(self, owner_id, wanted, have):
        """metafieldsSet for the fields whose value differs. Returns the changed field names."""
        have = {(m["namespace"], m["key"]): m["value"] for m in have}
        changes = [{"ownerId": owner_id, "namespace": ns, "key": key, "type": t, "value": v}
                   for ns, key, t, v in wanted if parsed(have.get((ns, key))) != parsed(v)]
        if self.apply:
            for i in range(0, len(changes), 25):
                check(self.pak.gql("mutation($m: [MetafieldsSetInput!]!) { metafieldsSet(metafields: $m) { metafields { id } userErrors { field message } } }",
                                   {"m": changes[i:i + 25]})["metafieldsSet"], "metafieldsSet")
        return [f"{c['namespace']}.{c['key']}" for c in changes]

    # ---------------- files ----------------
    def sync_files(self):
        main = self.files(self.main)
        have = self.by_name(self.pak)
        todo = [(fid, name) for fid, name in main.items() if name not in have]
        self.log(f"Files: {len(main)} in the main store, {len(todo)} not in LCM Pak yet")
        batch = []
        for fid, name in todo:
            url, kind, alt = self._sources[fid]
            if not url:
                self.note("File", name, "Problem", "the main store gives no download address for it")
                continue
            batch.append(({"originalSource": url, "contentType": kind, "alt": alt[:500], "filename": name}, name))
            if len(batch) == 20:
                self._create_files(batch)
                batch = []
        if batch:
            self._create_files(batch)
        if self.apply and todo:
            self.files(self.pak, refresh=True)

    def _create_files(self, batch):
        if not self.apply:
            for _, name in batch:
                self.note("File", name, "Would copy")
            return
        create = "mutation($f: [FileCreateInput!]!) { fileCreate(files: $f) { files { id } userErrors { field message } } }"
        created = []
        for item, name in [b for b in batch if b[0]["contentType"] == "VIDEO"]:
            try:
                errors = self._upload_video(item, name)
            except (requests.RequestException, RuntimeError) as error:
                errors = [{"message": str(error)[:300]}]
            self.note("File", name, "Failed" if errors else "Copied", "; ".join(e["message"] for e in errors))
        batch = [b for b in batch if b[0]["contentType"] != "VIDEO"]
        if not batch:
            return
        data = self.pak.gql(create, {"f": [item for item, _ in batch]})["fileCreate"]
        if not data["userErrors"]:
            created = [(made["id"], name) for (_, name), made in zip(batch, data["files"])]
        else:  # one bad file fails the group: one by one
            for item, name in batch:
                one = self.pak.gql(create, {"f": [item]})["fileCreate"]
                if one["userErrors"] and any("extension" in e["message"].lower() for e in one["userErrors"]):
                    one = self.pak.gql(create, {"f": [{k: v for k, v in item.items() if k != "filename"}]})["fileCreate"]
                if one["userErrors"]:
                    self.note("File", name, "Failed", "; ".join(e["message"] for e in one["userErrors"]))
                created += [(f["id"], name) for f in one.get("files") or []]
        self.wait_ready([fid for fid, _ in created])
        # What Shopify made of each file: ready (under which name) or failed (why)
        for i in range(0, len(created), 100):
            part = created[i:i + 100]
            nodes = self.pak.gql("""query($ids: [ID!]!) { nodes(ids: $ids) { id
              ... on MediaImage { fileStatus fileErrors { message } image { url } }
              ... on GenericFile { fileStatus fileErrors { message } url } } }""", {"ids": [fid for fid, _ in part]})["nodes"]
            found = {n["id"]: n for n in nodes if n}
            for fid, name in part:
                n = found.get(fid) or {}
                if n.get("fileStatus") == "FAILED":
                    self.note("File", name, "Failed", "Shopify could not process it: " + "; ".join(e["message"] for e in n.get("fileErrors") or []))
                    continue
                saved = file_name((n.get("image") or {}).get("url") or n.get("url"))
                self.note("File", name, "Copied", f"saved as {saved}" if saved and saved != name else "")

    def wait_ready(self, file_ids):
        """Shopify fetches a copied file in the background: wait until it is ready (or failed)."""
        pending = list(file_ids)
        for _ in range(60):
            if not pending:
                return
            nodes = self.pak.gql("query($ids: [ID!]!) { nodes(ids: $ids) { id ... on MediaImage { fileStatus } ... on Video { fileStatus } ... on GenericFile { fileStatus } } }", {"ids": pending[:100]})["nodes"]
            done = {n["id"] for n in nodes if n and n.get("fileStatus") in ("READY", "FAILED", None)}
            pending = [p for p in pending if p not in done]
            if pending:
                self.wait(3)

    def _upload_video(self, item, name):
        """Shopify takes a video only as an uploaded file: download it from the main store, then upload it."""
        source = requests.get(item["originalSource"], timeout=600)
        source.raise_for_status()
        data = source.content
        target = check(self.pak.gql(
            "mutation($i: [StagedUploadInput!]!) { stagedUploadsCreate(input: $i) { stagedTargets { url resourceUrl parameters { name value } } userErrors { field message } } }",
            {"i": [{"resource": "VIDEO", "filename": name, "mimeType": "video/mp4", "httpMethod": "POST", "fileSize": str(len(data))}]},
        )["stagedUploadsCreate"], "stagedUploadsCreate")["stagedTargets"][0]
        sent = requests.post(target["url"], data={p["name"]: p["value"] for p in target["parameters"]}, files={"file": (name, data, "video/mp4")}, timeout=900)
        if sent.status_code not in (200, 201, 204):
            return [{"message": f"video upload refused ({sent.status_code})"}]
        return self.pak.gql("mutation($f: [FileCreateInput!]!) { fileCreate(files: $f) { files { id } userErrors { field message } } }",
                            {"f": [{**item, "originalSource": target["resourceUrl"]}]})["fileCreate"]["userErrors"]

    # ---------------- field and metaobject definitions ----------------
    def sync_definitions(self):
        query = """query($owner: MetafieldOwnerType!, $first: Int!, $after: String) { metafieldDefinitions(ownerType: $owner, first: $first, after: $after) {
          pageInfo { hasNextPage endCursor } nodes { name namespace key description pinnedPosition type { name } validations { name value } } } }"""
        self.sync_metaobjects()
        for owner in METAFIELD_OWNERS:
            have = {(d["namespace"], d["key"]): d for d in paged(self.pak, query, "metafieldDefinitions", {"owner": owner})}
            wanted = [d for d in paged(self.main, query, "metafieldDefinitions", {"owner": owner}) if not SKIP_NAMESPACE.match(d["namespace"])]
            for d in wanted:
                name = f"{owner.lower()}.{d['namespace']}.{d['key']}"
                if (d["namespace"], d["key"]) in have:
                    continue
                if self.apply:
                    check(self.pak.gql("mutation($d: MetafieldDefinitionInput!) { metafieldDefinitionCreate(definition: $d) { createdDefinition { id } userErrors { field message } } }", {"d": {
                        "name": d["name"], "namespace": d["namespace"], "key": d["key"], "description": d["description"], "type": d["type"]["name"],
                        "ownerType": owner, "validations": [{"name": v["name"], "value": self.remap_validation(v["value"])} for v in d["validations"]]}})["metafieldDefinitionCreate"], name)
                self.note("Field definition", name, self.did("Created", "Would create"))
            for d in sorted((d for d in wanted if d.get("pinnedPosition") is not None), key=lambda d: d["pinnedPosition"]):
                mine = have.get((d["namespace"], d["key"]))
                if mine and mine.get("pinnedPosition") is not None:
                    continue
                name = f"{owner.lower()}.{d['namespace']}.{d['key']}"
                if self.apply:
                    check(self.pak.gql("mutation($i: MetafieldDefinitionIdentifierInput!) { metafieldDefinitionPin(identifier: $i) { pinnedDefinition { id } userErrors { field message } } }",
                                       {"i": {"ownerType": owner, "namespace": d["namespace"], "key": d["key"]}})["metafieldDefinitionPin"], name)
                self.note("Field pinned", name, self.did("Pinned", "Would pin"))

    def remap_validation(self, value):
        if "MetaobjectDefinition/" not in str(value):
            return value
        q = "query($first: Int!, $after: String) { metaobjectDefinitions(first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { id type } } }"
        main_types = {d["id"]: d["type"] for d in paged(self.main, q, "metaobjectDefinitions")}
        pak_ids = {d["type"]: d["id"] for d in paged(self.pak, q, "metaobjectDefinitions")}
        return re.sub(r"gid://shopify/MetaobjectDefinition/\d+", lambda m: pak_ids.get(main_types.get(m.group(0), ""), m.group(0)), str(value))

    def sync_metaobjects(self):
        query = """query($first: Int!, $after: String) { metaobjectDefinitions(first: $first, after: $after) { pageInfo { hasNextPage endCursor }
          nodes { type name description displayNameKey fieldDefinitions { key name description required type { name } validations { name value } } } } }"""
        pak_types = {d["type"] for d in paged(self.pak, "query($first: Int!, $after: String) { metaobjectDefinitions(first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { type } } }", "metaobjectDefinitions")}
        definitions = [d for d in paged(self.main, query, "metaobjectDefinitions") if not d["type"].startswith(("shopify--", "app--", "$app", "lcm_sync"))]
        for d in definitions:
            if d["type"] in pak_types:
                continue
            if self.apply:
                check(self.pak.gql("mutation($d: MetaobjectDefinitionCreateInput!) { metaobjectDefinitionCreate(definition: $d) { metaobjectDefinition { id } userErrors { field message } } }", {"d": {
                    "type": d["type"], "name": d["name"], "description": d["description"], "displayNameKey": d["displayNameKey"],
                    "fieldDefinitions": [{"key": f["key"], "name": f["name"], "description": f["description"], "required": f["required"], "type": f["type"]["name"],
                                          "validations": [{"name": v["name"], "value": self.remap_validation(v["value"])} for v in f["validations"]]} for f in d["fieldDefinitions"]]}})["metaobjectDefinitionCreate"], d["type"])
            self.note("Metaobject definition", d["type"], self.did("Created", "Would create"))
        entries_q = "query($type: String!, $first: Int!, $after: String) { metaobjects(type: $type, first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { id handle fields { key type value } } } }"
        for d in definitions:
            pak_entries = {e["handle"]: e for e in paged(self.pak, entries_q, "metaobjects", {"type": d["type"]})} if d["type"] in pak_types else {}
            for entry in paged(self.main, entries_q, "metaobjects", {"type": d["type"]}):
                name = f"{d['type']}/{entry['handle']}"
                fields = [{"key": f["key"], "value": self.remap_value(f["type"], f["value"])} for f in entry["fields"] if f["value"] is not None]
                fields = [f for f in fields if f["value"] is not None]
                mine = pak_entries.get(entry["handle"])
                if mine:
                    have = {f["key"]: f["value"] for f in mine["fields"]}
                    changed = [f for f in fields if parsed(have.get(f["key"])) != parsed(f["value"])]
                    if not changed:
                        continue
                    if self.apply:
                        check(self.pak.gql("mutation($id: ID!, $m: MetaobjectUpdateInput!) { metaobjectUpdate(id: $id, metaobject: $m) { metaobject { id } userErrors { field message } } }",
                                           {"id": mine["id"], "m": {"fields": changed}})["metaobjectUpdate"], name)
                    self.note("Metaobject", name, self.did("Updated", "Would update"), ", ".join(f["key"] for f in changed))
                else:
                    if self.apply:
                        check(self.pak.gql("mutation($m: MetaobjectCreateInput!) { metaobjectCreate(metaobject: $m) { metaobject { id } userErrors { field message } } }",
                                           {"m": {"type": d["type"], "handle": entry["handle"], "fields": fields}})["metaobjectCreate"], name)
                    self.note("Metaobject", name, self.did("Created", "Would create"))
        self.handles(self.pak, "metaobject", refresh=True)

    # ---------------- products ----------------
    def online_store(self):
        if not hasattr(self, "_publication"):
            self._publication = next((n["id"] for n in self.pak.gql("{ publications(first: 20) { nodes { id name } } }")["publications"]["nodes"] if n["name"] == "Online Store"), None)
        return self._publication

    def sync_products(self):
        pak = {p["handle"]: p for p in paged(self.pak, PRODUCT_QUERY, "products", size=3)}
        main_handles = set()
        in_use = set()  # LCM Pak files that stay on some product
        for p in paged(self.main, PRODUCT_QUERY, "products", size=3):
            main_handles.add(p["handle"])
            mine = pak.get(p["handle"])
            self._last_media = [m["id"] for m in mine["media"]["nodes"]] if mine else []
            try:
                if not mine:
                    mine = self.create_product(p)
                    if not mine:
                        continue
                self.update_product(p, mine)
            except RuntimeError as error:
                self.note("Product", p["handle"], "Failed", str(error)[:500])
            in_use.update(getattr(self, "_last_media", []))
        for handle, mine in pak.items():
            if handle not in main_handles:
                self.note("Product", handle, "Only in LCM Pak", "not changed")
                in_use.update(m["id"] for m in mine["media"]["nodes"])
        self.delete_old_images(in_use)

    def create_product(self, p):
        """A product only in the main store: created in LCM Pak as Draft, price 0, no stock."""
        options = sorted(p["options"], key=lambda o: o["position"])
        variants = []
        for v in p["variants"]["nodes"]:
            item = {"tracked": bool((v.get("inventoryItem") or {}).get("tracked"))}
            if v.get("sku"):
                item["sku"] = v["sku"]
            weight = ((v.get("inventoryItem") or {}).get("measurement") or {}).get("weight")
            if weight and weight.get("value") is not None:
                item["measurement"] = {"weight": {"unit": weight["unit"], "value": weight["value"]}}
            variants.append({"optionValues": [{"optionName": o["name"], "name": o["value"]} for o in v["selectedOptions"]],
                             "price": "0.00", "inventoryPolicy": v.get("inventoryPolicy") or "DENY", "inventoryItem": item,
                             **({"barcode": v["barcode"]} if v.get("barcode") else {})})
        data = {"handle": p["handle"], "title": p["title"], "descriptionHtml": p["descriptionHtml"], "vendor": p["vendor"],
                "productType": p["productType"], "tags": p["tags"], "status": "DRAFT", "templateSuffix": p.get("templateSuffix") or "",
                "seo": p["seo"], "productOptions": [{"name": o["name"], "position": o["position"], "values": [{"name": x["name"]} for x in o["optionValues"]]} for o in options],
                "variants": variants}
        if not self.apply:
            self.note("Product", p["handle"], "Would create", f"as Draft, price 0 (set the PKR price, then make it Active). {len(variants)} variants")
            self._last_media = []
            return None
        made = check(self.pak.gql("mutation($p: ProductSetInput!) { productSet(synchronous: true, input: $p) { product { id } userErrors { field message } } }",
                                  {"p": data})["productSet"], p["handle"])["product"]
        if self.online_store():
            self.pak.gql("mutation($id: ID!, $p: ID!) { publishablePublish(id: $id, input: [{publicationId: $p}]) { userErrors { field message } } }", {"id": made["id"], "p": self.online_store()})
        self.handles(self.pak, "product")[made["id"]] = p["handle"]
        self.note("Product", p["handle"], "Created", f"as Draft, price 0: set the PKR price, then make it Active. {len(variants)} variants")
        mine = self.pak.gql("query($id: ID!) { node(id: $id) { ... on Product { " + PRODUCT_FIELDS + " } } }", {"id": made["id"]})["node"]
        return mine

    def update_product(self, p, mine):
        changes = []
        fields = {}
        for key in ("title", "vendor", "productType"):
            if (p.get(key) or "") != (mine.get(key) or ""):
                fields[key] = p.get(key) or ""
        if not same_html(p["descriptionHtml"], mine["descriptionHtml"]):
            fields["descriptionHtml"] = p["descriptionHtml"]
        if sorted(p["tags"]) != sorted(mine["tags"]):
            fields["tags"] = p["tags"]
        if (p.get("templateSuffix") or "") != (mine.get("templateSuffix") or ""):
            fields["templateSuffix"] = p.get("templateSuffix") or ""
        if (p["seo"] or {}) != (mine["seo"] or {}):
            fields["seo"] = p["seo"]
        if fields:
            if self.apply:
                check(self.pak.gql("mutation($p: ProductUpdateInput!) { productUpdate(product: $p) { product { id } userErrors { field message } } }",
                                   {"p": {"id": mine["id"], **fields}})["productUpdate"], p["handle"])
            changes.append("details (" + ", ".join("description" if k == "descriptionHtml" else k for k in fields) + ")")

        variant_map, variant_notes = self.sync_variants(p, mine)
        changes += variant_notes
        media_notes = self.sync_media(p, mine, variant_map)
        changes += media_notes

        wanted, missing = self.wanted_fields(p["metafields"]["nodes"])
        changed = self.set_fields(mine["id"], wanted, mine["metafields"]["nodes"])
        if changed:
            changes.append("fields (" + ", ".join(changed) + ")")
        if missing:
            self.note("Product", p["handle"], "Problem", "fields not copied, the file or item they point to is not in LCM Pak: " + ", ".join(missing))
        if changes:
            self.note("Product", p["handle"], self.did("Updated", "Would update"), "; ".join(changes))

    # ----- variants -----
    def sync_variants(self, p, mine):
        """Match each main variant to LCM Pak's (by SKU, else by colour/size ignoring capitals). Rename option names and
        values to the main store's exact spelling, add missing variants, copy SKU, barcode, weight, tracking. Returns
        {main variant id: LCM Pak variant id}."""
        notes = []
        pak_variants = mine["variants"]["nodes"]
        by_sku = {}
        for v in pak_variants:
            if v.get("sku"):
                by_sku.setdefault(v["sku"], []).append(v)

        def key(v):
            return tuple(sorted((norm(o["name"]), norm(o["value"])) for o in v["selectedOptions"]))

        def loose(v):
            return tuple(sorted((norm(o["name"]), vnorm(o["value"])) for o in v["selectedOptions"]))

        by_options = {key(v): v for v in pak_variants}
        by_loose = {}
        for v in pak_variants:
            by_loose.setdefault(loose(v), v)
        mapping, used = {}, set()
        for v in p["variants"]["nodes"]:
            match = None
            if v.get("sku") and len(by_sku.get(v["sku"], [])) == 1:
                match = by_sku[v["sku"]][0]
            if not match or match["id"] in used:
                match = by_options.get(key(v))
            if not match or match["id"] in used:
                match = by_loose.get(loose(v))
            if match and match["id"] not in used:
                mapping[v["id"]] = match["id"]
                used.add(match["id"])

        # 1. Exact spelling of option names and values (e.g. "black" -> "Black")
        renames = self.rename_options(p, mine)
        if renames:
            notes.append("names (" + ", ".join(renames) + ")")

        # 2. Variants missing in LCM Pak. If LCM Pak also has variants the main store does not, the two stores have
        # different variants (e.g. "Variant-1" against "Black Abaya with Pink Cutdana", or one "Default Title" against
        # colours and sizes): adding would leave the old ones next to the new ones, so that product is only reported,
        # unless "replace variants" is chosen (then the main store's variants are added and LCM Pak's old ones deleted).
        missing = [v for v in p["variants"]["nodes"] if v["id"] not in mapping]
        extra = [v for v in pak_variants if v["id"] not in used]
        standalone = len(pak_variants) == 1 and pak_variants[0]["title"] == "Default Title"
        if missing and extra and self.replace_variants:
            return self.replace_all_variants(p, mine, mapping, pak_variants, key), notes + [
                f"variants replaced to match the main store ({len(p['variants']['nodes'])} variants; LCM Pak's old ones: {', '.join(v['title'] for v in extra)})"]
        if missing and extra and not self.replace_variants:
            self.note("Variants differ", p["handle"], "Problem",
                      f"main store: {', '.join(v['title'] for v in p['variants']['nodes'])} | LCM Pak: {', '.join(v['title'] for v in pak_variants)}. "
                      "Not changed. To make LCM Pak the same, run with replace variants = yes (LCM Pak's old variants of this product are deleted).")
            return mapping, notes
        if missing:
            price = next((v["price"] for v in pak_variants if v.get("price") is not None), "0.00")
            new = []
            for v in missing:
                item = {"tracked": bool((v.get("inventoryItem") or {}).get("tracked"))}
                if v.get("sku"):
                    item["sku"] = v["sku"]
                weight = ((v.get("inventoryItem") or {}).get("measurement") or {}).get("weight")
                if weight and weight.get("value") is not None:
                    item["measurement"] = {"weight": {"unit": weight["unit"], "value": weight["value"]}}
                new.append({"optionValues": [{"optionName": o["name"], "name": o["value"]} for o in v["selectedOptions"]],
                            "price": price, "inventoryPolicy": v.get("inventoryPolicy") or "DENY", "inventoryItem": item,
                            **({"barcode": v["barcode"]} if v.get("barcode") else {})})
            if self.apply:
                made = check(self.pak.gql("mutation($p: ID!, $v: [ProductVariantsBulkInput!]!, $s: ProductVariantsBulkCreateStrategy) { productVariantsBulkCreate(productId: $p, variants: $v, strategy: $s) { productVariants { id selectedOptions { name value } } userErrors { field message } } }",
                                          {"p": mine["id"], "v": new, "s": "REMOVE_STANDALONE_VARIANT" if standalone else "DEFAULT"})["productVariantsBulkCreate"], p["handle"])["productVariants"]
                made_by = {key(v): v["id"] for v in made}
                for v in missing:
                    if key(v) in made_by:
                        mapping[v["id"]] = made_by[key(v)]
            notes.append(f"{len(missing)} variants added ({', '.join(v['title'] for v in missing)}) at this product's LCM Pak price {price}")

        # 3. Only in LCM Pak: deleted when replacing (after the new ones exist), otherwise listed
        if extra and missing and self.replace_variants:
            old = [v for v in extra if not (standalone and v["title"] == "Default Title")]
            if self.apply and old:
                check(self.pak.gql("mutation($p: ID!, $ids: [ID!]!) { productVariantsBulkDelete(productId: $p, variantsIds: $ids) { product { id } userErrors { field message } } }",
                                   {"p": mine["id"], "ids": [v["id"] for v in old]})["productVariantsBulkDelete"], p["handle"])
            notes.append(f"old LCM Pak variants {self.did('deleted', 'would be deleted')}: {', '.join(v['title'] for v in extra)}")
        elif extra:
            self.note("Variant", p["handle"], "Only in LCM Pak", ", ".join(v["title"] for v in extra) + " (not deleted)")

        # 4. SKU, barcode, weight, tracking, selling when out of stock
        updates = []
        pak_by_id = {v["id"]: v for v in pak_variants}
        for v in p["variants"]["nodes"]:
            target = pak_by_id.get(mapping.get(v["id"]))
            if not target:
                continue
            change, item = {}, {}
            if (v.get("sku") or "") != (target.get("sku") or ""):
                item["sku"] = v.get("sku") or ""
            mw = ((v.get("inventoryItem") or {}).get("measurement") or {}).get("weight")
            tw = ((target.get("inventoryItem") or {}).get("measurement") or {}).get("weight")
            if mw and mw.get("value") is not None and (not tw or (mw["unit"], float(mw["value"])) != (tw.get("unit"), float(tw.get("value") or 0))):
                item["measurement"] = {"weight": {"unit": mw["unit"], "value": mw["value"]}}
            if bool((v.get("inventoryItem") or {}).get("tracked")) != bool((target.get("inventoryItem") or {}).get("tracked")):
                item["tracked"] = bool((v.get("inventoryItem") or {}).get("tracked"))
            if (v.get("barcode") or "") != (target.get("barcode") or ""):
                change["barcode"] = v.get("barcode") or ""
            if v.get("inventoryPolicy") and v["inventoryPolicy"] != target.get("inventoryPolicy"):
                change["inventoryPolicy"] = v["inventoryPolicy"]
            if item:
                change["inventoryItem"] = item
            if change:
                updates.append({"id": target["id"], **change})
        if updates:
            if self.apply:
                check(self.pak.gql("mutation($p: ID!, $v: [ProductVariantsBulkInput!]!) { productVariantsBulkUpdate(productId: $p, variants: $v) { productVariants { id } userErrors { field message } } }",
                                   {"p": mine["id"], "v": updates})["productVariantsBulkUpdate"], p["handle"])
            notes.append(f"{len(updates)} variants (SKU / weight / barcode / stock tracking)")
        return mapping, notes

    def replace_all_variants(self, p, mine, mapping, pak_variants, key):
        """Give the product exactly the main store's options and variants (productSet). Variants that already match keep
        their LCM Pak price; new ones get the product's LCM Pak price; LCM Pak's other variants are removed."""
        price = next((v["price"] for v in pak_variants if v.get("price") is not None), "0.00")
        pak_by_id = {v["id"]: v for v in pak_variants}
        variants = []
        for v in p["variants"]["nodes"]:
            item = {"tracked": bool((v.get("inventoryItem") or {}).get("tracked"))}
            if v.get("sku"):
                item["sku"] = v["sku"]
            weight = ((v.get("inventoryItem") or {}).get("measurement") or {}).get("weight")
            if weight and weight.get("value") is not None:
                item["measurement"] = {"weight": {"unit": weight["unit"], "value": weight["value"]}}
            kept = pak_by_id.get(mapping.get(v["id"]))
            variants.append({**({"id": kept["id"]} if kept else {}),
                             "optionValues": [{"optionName": o["name"], "name": o["value"]} for o in v["selectedOptions"]],
                             "price": (kept or {}).get("price") or price, "inventoryPolicy": v.get("inventoryPolicy") or "DENY", "inventoryItem": item})
        options = [{"name": o["name"], "position": o["position"], "values": [{"name": x["name"]} for x in o["optionValues"]]}
                   for o in sorted(p["options"], key=lambda o: o["position"])]
        if not self.apply:
            return mapping
        check(self.pak.gql("mutation($id: ID!, $p: ProductSetInput!) { productSet(synchronous: true, identifier: {id: $id}, input: $p) { product { id } userErrors { field message } } }",
                           {"id": mine["id"], "p": {"productOptions": options, "variants": variants}})["productSet"], p["handle"])
        fresh = self.pak.gql("query($id: ID!) { node(id: $id) { ... on Product { " + PRODUCT_FIELDS + " } } }", {"id": mine["id"]})["node"]
        mine["variants"], mine["options"] = fresh["variants"], fresh["options"]
        by_key = {key(v): v["id"] for v in fresh["variants"]["nodes"]}
        return {v["id"]: by_key[key(v)] for v in p["variants"]["nodes"] if key(v) in by_key}

    def rename_options(self, p, mine):
        done = []
        pak_options = {norm(o["name"]): o for o in mine["options"]}
        for o in p["options"]:
            target = pak_options.get(norm(o["name"]))
            if not target:
                continue
            option = {"id": target["id"]}
            if target["name"] != o["name"]:
                option["name"] = o["name"]
                done.append(f"{target['name']} -> {o['name']}")
            values = {norm(v["name"]): v for v in target["optionValues"]}
            loose_values = {}
            for v in target["optionValues"]:
                loose_values.setdefault(vnorm(v["name"]), v)
            to_update = []
            for v in o["optionValues"]:
                current = values.get(norm(v["name"])) or loose_values.get(vnorm(v["name"]))
                if current and current["name"] != v["name"]:
                    to_update.append({"id": current["id"], "name": v["name"]})
                    done.append(f"{current['name']} -> {v['name']}")
            if (len(option) > 1 or to_update) and self.apply:
                check(self.pak.gql("mutation($p: ID!, $o: OptionUpdateInput!, $u: [OptionValueUpdateInput!]) { productOptionUpdate(productId: $p, option: $o, optionValuesToUpdate: $u) { product { id } userErrors { field message } } }",
                                   {"p": mine["id"], "o": option, "u": to_update or None})["productOptionUpdate"], p["handle"])
        return done

    # ----- images -----
    def sync_media(self, p, mine, variant_map):
        """Make LCM Pak's images the same files, in the same order, with each colour pointing at the same image."""
        main_names = self.files(self.main)
        pak_ids = self.by_name(self.pak)
        wanted, missing = [], []
        for m in p["media"]["nodes"]:
            name = main_names.get(m["id"])
            if name and pak_ids.get(name):
                wanted.append(pak_ids[name])
            else:
                missing.append(name or m["id"])
        current = [m["id"] for m in mine["media"]["nodes"]]
        self._last_media = current  # until the new images are in place
        notes = []
        if missing:
            if self.apply:
                self.note("Product images", p["handle"], "Problem", f"{len(missing)} images are not in LCM Pak's Files (copy failed?): {', '.join(missing[:5])}")
                return notes  # never take images off when the new ones are not all there
            notes.append(f"images: {len(missing)} new images will be copied first")
            return notes
        variant_media = {}
        for v in p["variants"]["nodes"]:
            media = (v.get("media") or {}).get("nodes") or []
            target = variant_map.get(v["id"])
            if media and target:
                name = main_names.get(media[0]["id"])
                if name and pak_ids.get(name):
                    variant_media[target] = pak_ids[name]
        pak_variant_media = {v["id"]: ((v.get("media") or {}).get("nodes") or [{}])[0].get("id") for v in mine["variants"]["nodes"]}
        relink = [(vid, mid) for vid, mid in variant_media.items() if pak_variant_media.get(vid) != mid]
        if current == wanted and not relink:
            self._last_media = wanted
            return notes
        add = [i for i in wanted if i not in current]
        remove = [i for i in current if i not in wanted]
        if current != wanted:
            notes.append(f"images replaced to match ({len(add)} added, {len(remove)} taken off, order set)" if add or remove else "image order set")
        if relink:
            notes.append(f"{len(relink)} colour images linked")
        if not self.apply:
            return notes
        if add:
            for i in range(0, len(add), 20):
                check(self.pak.gql("mutation($f: [FileUpdateInput!]!) { fileUpdate(files: $f) { files { id } userErrors { field message } } }",
                                   {"f": [{"id": fid, "referencesToAdd": [mine["id"]]} for fid in add[i:i + 20]]})["fileUpdate"], p["handle"])
            self.wait_media(mine["id"], add)
        if relink:
            check(self.pak.gql("mutation($p: ID!, $v: [ProductVariantsBulkInput!]!) { productVariantsBulkUpdate(productId: $p, variants: $v) { productVariants { id } userErrors { field message } } }",
                               {"p": mine["id"], "v": [{"id": v, "mediaId": m} for v, m in relink]})["productVariantsBulkUpdate"], p["handle"])
        if current != wanted:
            moved = check(self.pak.gql("mutation($id: ID!, $m: [MoveInput!]!) { productReorderMedia(id: $id, moves: $m) { job { id done } mediaUserErrors { field message } } }",
                                       {"id": mine["id"], "m": [{"id": mid, "newPosition": str(pos)} for pos, mid in enumerate(wanted)]})["productReorderMedia"], p["handle"])
            self.wait_job((moved or {}).get("job"))
        if remove:
            for i in range(0, len(remove), 20):
                check(self.pak.gql("mutation($f: [FileUpdateInput!]!) { fileUpdate(files: $f) { files { id } userErrors { field message } } }",
                                   {"f": [{"id": fid, "referencesToRemove": [mine["id"]]} for fid in remove[i:i + 20]]})["fileUpdate"], p["handle"])
            self.detached.update(remove)
        self._last_media = wanted
        return notes

    def wait_media(self, product_id, media_ids):
        for _ in range(40):
            nodes = self.pak.gql("query($id: ID!) { product(id: $id) { media(first: 100) { nodes { id status } } } }", {"id": product_id})["product"]["media"]["nodes"]
            status = {m["id"]: m["status"] for m in nodes}
            if all(status.get(i) in ("READY", "FAILED") for i in media_ids):
                return
            self.wait(3)

    def wait_job(self, job):
        for _ in range(30):
            if not job or job.get("done"):
                return
            self.wait(2)
            job = self.pak.gql("query($id: ID!) { job(id: $id) { id done } }", {"id": job["id"]})["job"]

    def delete_old_images(self, in_use):
        """Images taken off products are deleted from LCM Pak's Files only when the main store no longer has a file with
        that name and no LCM Pak product still shows it. Everything else stays in Files."""
        main_names = set(self.files(self.main).values())
        pak_names = self.files(self.pak)
        old = [fid for fid in self.detached if fid not in in_use and pak_names.get(fid) not in main_names]
        if not old:
            return
        for i in range(0, len(old), 50):
            check(self.pak.gql("mutation($ids: [ID!]!) { fileDelete(fileIds: $ids) { deletedFileIds userErrors { field message } } }", {"ids": old[i:i + 50]})["fileDelete"], "fileDelete")
        for fid in old:
            self.note("Old image", pak_names.get(fid, fid), "Deleted", "replaced in the main store")

    # ---------------- collections ----------------
    def sync_collections(self):
        query = """query($first: Int!, $after: String) { collections(first: $first, after: $after) { pageInfo { hasNextPage endCursor }
          nodes { id handle title descriptionHtml sortOrder templateSuffix seo { title description } image { url altText }
            ruleSet { appliedDisjunctively rules { column relation condition conditionObject { ... on CollectionRuleMetafieldCondition { metafieldDefinition { id namespace key } } } } }
            metafields(first: 30) { nodes { namespace key type value } } } } }"""
        pak = {c["handle"]: c for c in paged(self.pak, query, "collections", size=10)}
        main_handles = set()
        for c in paged(self.main, query, "collections", size=10):
            main_handles.add(c["handle"])
            try:
                self.sync_collection(c, pak.get(c["handle"]))
            except RuntimeError as error:
                self.note("Collection", c["handle"], "Failed", str(error)[:500])
        for handle in pak:
            if handle not in main_handles:
                self.note("Collection", handle, "Only in LCM Pak", "not changed")

    def rules(self, c, shop_is_main):
        if not c.get("ruleSet"):
            return None
        out = []
        for r in c["ruleSet"]["rules"]:
            rule = {"column": r["column"], "relation": r["relation"], "condition": r["condition"]}
            definition = ((r.get("conditionObject") or {}).get("metafieldDefinition") or {})
            if definition:
                rule["conditionObjectId"] = self.pak_definition(definition) if shop_is_main else definition.get("id")
            out.append(rule)
        return {"appliedDisjunctively": c["ruleSet"]["appliedDisjunctively"], "rules": out}

    def pak_definition(self, definition):
        found = self.pak.gql("query($n: String!, $k: String!) { metafieldDefinitions(ownerType: PRODUCT, namespace: $n, key: $k, first: 5) { nodes { id namespace key } } }",
                             {"n": definition["namespace"], "k": definition["key"]})["metafieldDefinitions"]["nodes"]
        return next((d["id"] for d in found if d["namespace"] == definition["namespace"] and d["key"] == definition["key"]), None)

    def sync_collection(self, c, mine):
        if c["handle"] == "frontpage":
            return
        members_q = "query($id: ID!, $first: Int!, $after: String) { collection(id: $id) { products(first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { handle } } } }"
        data = {"title": c["title"], "descriptionHtml": c["descriptionHtml"], "sortOrder": c["sortOrder"], "templateSuffix": c["templateSuffix"] or "", "seo": c["seo"]}
        wanted_rules = self.rules(c, True)
        changes = []
        if not mine:
            data["handle"] = c["handle"]
            if c["image"]:
                data["image"] = {"src": c["image"]["url"], "altText": c["image"]["altText"]}
            if wanted_rules:
                data["ruleSet"] = wanted_rules
            fields, _ = self.wanted_fields(c["metafields"]["nodes"])
            if fields:
                data["metafields"] = [{"namespace": ns, "key": k, "type": t, "value": v} for ns, k, t, v in fields]
            if self.apply:
                mine = check(self.pak.gql("mutation($c: CollectionInput!) { collectionCreate(input: $c) { collection { id handle } userErrors { field message } } }", {"c": data})["collectionCreate"], c["handle"])["collection"]
                if self.online_store():
                    self.pak.gql("mutation($id: ID!, $p: ID!) { publishablePublish(id: $id, input: [{publicationId: $p}]) { userErrors { field message } } }", {"id": mine["id"], "p": self.online_store()})
                self.handles(self.pak, "collection")[mine["id"]] = c["handle"]
            self.note("Collection", c["handle"], self.did("Created", "Would create"), "smart" if wanted_rules else "manual")
            if not mine:
                return
        else:
            update = {k: v for k, v in data.items() if (mine.get(k) or "") != (v or "") and not (k == "descriptionHtml" and same_html(mine.get(k), v))}
            if c.get("image") and file_name(c["image"]["url"]) != file_name((mine.get("image") or {}).get("url")):
                update["image"] = {"src": c["image"]["url"], "altText": c["image"]["altText"]}
            have_rules = self.rules(mine, False)
            if wanted_rules and wanted_rules != have_rules:
                update["ruleSet"] = wanted_rules
            if update:
                if self.apply:
                    check(self.pak.gql("mutation($c: CollectionInput!) { collectionUpdate(input: $c) { collection { id } userErrors { field message } } }",
                                       {"c": {"id": mine["id"], **update}})["collectionUpdate"], c["handle"])
                changes.append(", ".join("description" if k == "descriptionHtml" else ("rules" if k == "ruleSet" else k) for k in update))
            fields, _ = self.wanted_fields(c["metafields"]["nodes"])
            changed = self.set_fields(mine["id"], fields, mine["metafields"]["nodes"])
            if changed:
                changes.append("fields (" + ", ".join(changed) + ")")
        if not wanted_rules:  # manual collection: same products (products that are only in LCM Pak stay)
            pak_products = {v: k for k, v in self.handles(self.pak, "product").items()}
            want = [h for h in (n["handle"] for n in paged(self.main, members_q, "collection.products", {"id": c["id"]}, size=250))]
            have = [n["handle"] for n in paged(self.pak, members_q, "collection.products", {"id": mine["id"]}, size=250)] if mine.get("id") else []
            main_products = set(self.handles(self.main, "product").values())
            add = [pak_products[h] for h in want if h not in have and h in pak_products]
            remove = [pak_products[h] for h in have if h not in want and h in main_products and h in pak_products]
            if self.apply:
                for i in range(0, len(add), 250):
                    check(self.pak.gql("mutation($id: ID!, $p: [ID!]!) { collectionAddProducts(id: $id, productIds: $p) { collection { id } userErrors { field message } } }",
                                       {"id": mine["id"], "p": add[i:i + 250]})["collectionAddProducts"], c["handle"])
                for i in range(0, len(remove), 250):
                    check(self.pak.gql("mutation($id: ID!, $p: [ID!]!) { collectionRemoveProducts(id: $id, productIds: $p) { job { id } userErrors { field message } } }",
                                       {"id": mine["id"], "p": remove[i:i + 250]})["collectionRemoveProducts"], c["handle"])
            if add or remove:
                changes.append(f"products ({len(add)} added, {len(remove)} taken out)")
        if changes:
            self.note("Collection", c["handle"], self.did("Updated", "Would update"), "; ".join(changes))

    # ---------------- pages ----------------
    def sync_pages(self):
        query = "query($first: Int!, $after: String) { pages(first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { id handle title body isPublished templateSuffix } } }"
        pak = {p["handle"]: p for p in paged(self.pak, query, "pages", size=100)}
        main_handles = set()
        for p in paged(self.main, query, "pages", size=100):
            main_handles.add(p["handle"])
            if p["handle"] in SKIP_PAGES:
                continue
            mine = pak.get(p["handle"])
            data = {"title": p["title"], "body": p["body"], "isPublished": p["isPublished"], "templateSuffix": p["templateSuffix"] or ""}
            try:
                if not mine:
                    if self.apply:
                        check(self.pak.gql("mutation($p: PageCreateInput!) { pageCreate(page: $p) { page { id } userErrors { field message } } }", {"p": {"handle": p["handle"], **data}})["pageCreate"], p["handle"])
                    self.note("Page", p["handle"], self.did("Created", "Would create"))
                    continue
                update = {k: v for k, v in data.items() if (mine.get(k) if mine.get(k) is not None else "") != v and not (k == "body" and same_html(mine.get(k), v))}
                if update:
                    if self.apply:
                        check(self.pak.gql("mutation($id: ID!, $p: PageUpdateInput!) { pageUpdate(id: $id, page: $p) { page { id } userErrors { field message } } }", {"id": mine["id"], "p": update})["pageUpdate"], p["handle"])
                    self.note("Page", p["handle"], self.did("Updated", "Would update"), ", ".join("text" if k == "body" else k for k in update))
            except RuntimeError as error:
                self.note("Page", p["handle"], "Failed", str(error)[:500])
        for handle in pak:
            if handle not in main_handles and handle not in SKIP_PAGES:
                self.note("Page", handle, "Only in LCM Pak", "not changed")

    # ---------------- blogs and articles ----------------
    def sync_blogs(self):
        blogs_q = "query($first: Int!, $after: String) { blogs(first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { id handle title templateSuffix } } }"
        articles_q = """query($id: ID!, $first: Int!, $after: String) { blog(id: $id) { articles(first: $first, after: $after) { pageInfo { hasNextPage endCursor }
          nodes { id handle title body summary tags isPublished templateSuffix author { name } image { url altText } } } } }"""
        pak_blogs = {b["handle"]: b for b in paged(self.pak, blogs_q, "blogs", size=50)}
        for b in paged(self.main, blogs_q, "blogs", size=50):
            mine = pak_blogs.get(b["handle"])
            if not mine:
                if self.apply:
                    mine = check(self.pak.gql("mutation($b: BlogCreateInput!) { blogCreate(blog: $b) { blog { id handle title templateSuffix } userErrors { field message } } }",
                                              {"b": {"handle": b["handle"], "title": b["title"], "templateSuffix": b["templateSuffix"]}})["blogCreate"], b["handle"])["blog"]
                self.note("Blog", b["handle"], self.did("Created", "Would create"))
            elif mine["title"] != b["title"]:
                if self.apply:
                    check(self.pak.gql("mutation($id: ID!, $b: BlogUpdateInput!) { blogUpdate(id: $id, blog: $b) { blog { id } userErrors { field message } } }", {"id": mine["id"], "b": {"title": b["title"]}})["blogUpdate"], b["handle"])
                self.note("Blog", b["handle"], self.did("Updated", "Would update"), "title")
            pak_articles = {a["handle"]: a for a in paged(self.pak, articles_q, "blog.articles", {"id": mine["id"]})} if mine else {}
            main_handles = set()
            for a in paged(self.main, articles_q, "blog.articles", {"id": b["id"]}):
                main_handles.add(a["handle"])
                name = f"{b['handle']}/{a['handle']}"
                try:
                    self.sync_article(a, pak_articles.get(a["handle"]), mine, name)
                except RuntimeError as error:
                    self.note("Article", name, "Failed", str(error)[:500])
            for handle in pak_articles:
                if handle not in main_handles:
                    self.note("Article", f"{b['handle']}/{handle}", "Only in LCM Pak", "not changed")

    def sync_article(self, a, mine, blog, name):
        author = (a.get("author") or {}).get("name") or "LC Modest Wear"
        data = {"title": a["title"], "body": a["body"], "summary": a["summary"] or "", "tags": a["tags"], "isPublished": a["isPublished"], "templateSuffix": a.get("templateSuffix") or ""}
        image = {"url": a["image"]["url"], "altText": a["image"]["altText"]} if a.get("image") else None
        if not mine:
            if self.apply and blog:
                check(self.pak.gql("mutation($a: ArticleCreateInput!) { articleCreate(article: $a) { article { id } userErrors { field message } } }",
                                   {"a": {"blogId": blog["id"], "handle": a["handle"], "author": {"name": author}, **data, **({"image": image} if image else {})}})["articleCreate"], name)
            self.note("Article", name, self.did("Created", "Would create"))
            return
        update = {}
        for k, v in data.items():
            have = mine.get(k)
            if k == "tags":
                if sorted(have or []) != sorted(v):
                    update[k] = v
            elif k in ("body", "summary"):
                if not same_html(have, v):
                    update[k] = v
            elif (have if have is not None else "") != v:
                update[k] = v
        if (mine.get("author") or {}).get("name") != author:
            update["author"] = {"name": author}
        if file_name((a.get("image") or {}).get("url")) != file_name((mine.get("image") or {}).get("url")) and image:
            update["image"] = image
        if update:
            if self.apply:
                check(self.pak.gql("mutation($id: ID!, $a: ArticleUpdateInput!) { articleUpdate(id: $id, article: $a) { article { id } userErrors { field message } } }",
                                   {"id": mine["id"], "a": update})["articleUpdate"], name)
            self.note("Article", name, self.did("Updated", "Would update"), ", ".join({"body": "text", "summary": "excerpt"}.get(k, k) for k in update))

    # ---------------- menus ----------------
    def sync_menus(self):
        item = "title type url resourceId tags"
        query = f"""query($first: Int!, $after: String) {{ menus(first: $first, after: $after) {{ pageInfo {{ hasNextPage endCursor }}
          nodes {{ id handle title items {{ {item} items {{ {item} items {{ {item} }} }} }} }} }} }}"""
        pak = {m["handle"]: m for m in paged(self.pak, query, "menus", size=50)}
        kinds = {"PRODUCT": "product", "COLLECTION": "collection", "PAGE": "page", "BLOG": "blog", "METAOBJECT": "metaobject"}

        def convert(items):
            out = []
            for i in items:
                entry = {"title": i["title"], "type": i["type"], "url": i["url"], "tags": i.get("tags") or []}
                if i["type"] in kinds:
                    entry["resourceId"] = self.same(kinds[i["type"]], i["resourceId"])
                    if not entry["resourceId"]:
                        entry["type"], entry["url"] = "HTTP", urlparse(i["url"] or "/").path or "/"
                elif i["type"] in ("ARTICLE", "SHOP_POLICY", "CUSTOMER_ACCOUNT_PAGE"):
                    entry["type"], entry["url"] = "HTTP", urlparse(i["url"] or "/").path or "/"
                if entry["type"] == "HTTP" and not entry["url"]:
                    entry["url"] = "/"
                if i.get("items"):
                    entry["items"] = convert(i["items"])
                out.append(entry)
            return out

        def shape(items):
            return [(i["title"], urlparse(i.get("url") or "").path.rstrip("/"), shape(i.get("items") or [])) for i in items]

        for m in paged(self.main, query, "menus", size=50):
            mine = pak.get(m["handle"])
            if mine and mine["title"] == m["title"] and shape(mine["items"]) == shape(m["items"]):
                continue
            items = convert(m["items"])
            if self.apply:
                if mine:
                    check(self.pak.gql("mutation($id: ID!, $t: String!, $h: String, $i: [MenuItemUpdateInput!]!) { menuUpdate(id: $id, title: $t, handle: $h, items: $i) { menu { id } userErrors { field message } } }",
                                       {"id": mine["id"], "t": m["title"], "h": m["handle"], "i": items})["menuUpdate"], m["handle"])
                else:
                    check(self.pak.gql("mutation($t: String!, $h: String!, $i: [MenuItemCreateInput!]!) { menuCreate(title: $t, handle: $h, items: $i) { menu { id } userErrors { field message } } }",
                                       {"t": m["title"], "h": m["handle"], "i": items})["menuCreate"], m["handle"])
            self.note("Menu", m["handle"], self.did("Updated" if mine else "Created", "Would update" if mine else "Would create"), f"{len(items)} items")

    # ---------------- redirects ----------------
    def sync_redirects(self):
        query = "query($first: Int!, $after: String) { urlRedirects(first: $first, after: $after) { pageInfo { hasNextPage endCursor } nodes { id path target } } }"
        pak = {r["path"]: r for r in paged(self.pak, query, "urlRedirects", size=250)}
        for r in paged(self.main, query, "urlRedirects", size=250):
            mine = pak.get(r["path"])
            if mine and mine["target"] == r["target"]:
                continue
            if self.apply:
                if mine:
                    check(self.pak.gql("mutation($id: ID!, $r: UrlRedirectInput!) { urlRedirectUpdate(id: $id, urlRedirect: $r) { urlRedirect { id } userErrors { field message } } }",
                                       {"id": mine["id"], "r": {"path": r["path"], "target": r["target"]}})["urlRedirectUpdate"], r["path"])
                else:
                    check(self.pak.gql("mutation($r: UrlRedirectInput!) { urlRedirectCreate(urlRedirect: $r) { urlRedirect { id } userErrors { field message } } }",
                                       {"r": {"path": r["path"], "target": r["target"]}})["urlRedirectCreate"], r["path"])
            self.note("Redirect", r["path"], self.did("Updated" if mine else "Created", "Would update" if mine else "Would create"), r["target"])

    # ---------------- running ----------------
    def run(self, parts=PARTS):
        steps = {"files": self.sync_files, "definitions": self.sync_definitions, "products": self.sync_products,
                 "collections": self.sync_collections, "pages": self.sync_pages, "blogs": self.sync_blogs,
                 "menus": self.sync_menus, "redirects": self.sync_redirects}
        for part in PARTS:  # always in this order: files before the products and fields that use them
            if part not in parts:
                continue
            self.log(f"--- {part}")
            started = time.time()
            try:
                steps[part]()
            except RuntimeError as error:
                self.note(part.title(), "", "Failed", str(error)[:800])
                self.log(f"{part} stopped: {error}")
            self.log(f"    ({int(time.time() - started)} s)")
