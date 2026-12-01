"""Content sync, offline, with pretend stores."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lcm_sync.content import ContentSync  # noqa: E402
from lcm_sync.report import Report  # noqa: E402
from tests.fakes import FakeShop, image, product  # noqa: E402

COLOUR = {"Color": ["Black", "Olive"], "Size": ["52", "54"]}


def main_store():
    variants = [{"id": f"mv{i}", "sku": f"LC-1-{i}", "options": {"Color": c, "Size": s}, "media": m}
                for i, (c, s, m) in enumerate([("Black", "52", "M1"), ("Black", "54", "M1"), ("Olive", "52", "M2"), ("Olive", "54", "M2")])]
    return FakeShop("International", {
        "files": [image("M1", "black-front.jpg"), image("M2", "olive-front.jpg"), image("M3", "detail.jpg")],
        "products": [product(1, "stone-abaya", media=["M1", "M2", "M3"], variants=variants, options=COLOUR, title="Stone Abaya")],
    })


def pak_store(media=("P_OLD",), files=None, variants=None):
    files = files if files is not None else [image("P1", "black-front.jpg"), image("P2", "olive-front.jpg"), image("P3", "detail.jpg"), image("P_OLD", "old-photo.jpg")]
    variants = variants or [{"id": f"pv{i}", "sku": f"LC-1-{i}", "options": {"Color": c, "Size": s}, "price": "25000.00"}
                            for i, (c, s) in enumerate([("black", "52"), ("black", "54"), ("olive", "52"), ("olive", "54")])]
    return FakeShop("LCM Pak", {"files": files, "products": [product(9, "stone-abaya", media=media, variants=variants,
                                                                         options={"Color": ["black", "olive"], "Size": ["52", "54"]}, title="Stone Abaya", status="DRAFT")]})


def run(main, pak, apply, parts=("products",)):
    tmp = tempfile.mkdtemp()
    report = Report(os.path.join(tmp, "r.csv"), "t", log=lambda *a: None)
    ContentSync(main, pak, report, apply=apply, log=lambda *a: None, wait=lambda s: None).run(parts)
    return report.rows


class ContentTests(unittest.TestCase):
    def test_test_mode_changes_nothing(self):
        pak = pak_store()
        rows = run(main_store(), pak, apply=False)
        self.assertEqual(pak.calls, [])
        detail = next(r[3] for r in rows if r[1] == "stone-abaya" and r[2] == "Would update")
        self.assertIn("images replaced", detail)
        self.assertIn("black -> Black", detail)

    def test_images_replaced_in_main_order_with_colour_links_and_old_file_deleted(self):
        pak = pak_store()
        run(main_store(), pak, apply=True)
        added = [f["id"] for call in pak.mutations("fileUpdate") for f in call["f"] if f.get("referencesToAdd")]
        removed = [f["id"] for call in pak.mutations("fileUpdate") for f in call["f"] if f.get("referencesToRemove")]
        self.assertEqual(added, ["P1", "P2", "P3"])
        self.assertEqual(removed, ["P_OLD"])
        order = [m["id"] for m in pak.mutations("productReorderMedia")[0]["m"]]
        self.assertEqual(order, ["P1", "P2", "P3"])
        links = {x["id"]: x["mediaId"] for call in pak.mutations("productVariantsBulkUpdate") for x in call["v"] if "mediaId" in x}
        self.assertEqual(links, {"pv0": "P1", "pv1": "P1", "pv2": "P2", "pv3": "P2"})
        self.assertEqual(pak.mutations("fileDelete"), [{"ids": ["P_OLD"]}])
        # the order of operations: new images on, colours linked, order set, old ones off
        names = [n for n, _ in pak.calls if n in ("fileUpdate", "productVariantsBulkUpdate", "productReorderMedia", "fileDelete")]
        self.assertEqual(names, ["fileUpdate", "productVariantsBulkUpdate", "productReorderMedia", "fileUpdate", "fileDelete"])

    def test_old_image_kept_in_files_when_the_main_store_still_has_it(self):
        files = [image("P1", "black-front.jpg"), image("P2", "olive-front.jpg"), image("P3", "detail.jpg"), image("P_OLD", "old-photo.jpg")]
        main = main_store()
        main.data["files"].append(image("M9", "old-photo.jpg"))  # still in the main store's Files
        pak = pak_store(files=files)
        run(main, pak, apply=True)
        self.assertEqual(pak.mutations("fileDelete"), [])

    def test_nothing_taken_off_when_a_new_image_is_missing_in_pak(self):
        pak = pak_store(files=[image("P1", "black-front.jpg"), image("P_OLD", "old-photo.jpg")])
        rows = run(main_store(), pak, apply=True)
        self.assertEqual(pak.mutations("fileUpdate"), [])
        self.assertTrue(any(r[0] == "Product images" and r[2] == "Problem" for r in rows))

    def test_same_images_same_order_no_change(self):
        pak = pak_store(media=("P1", "P2", "P3"))
        for v, m in zip(pak.data["products"][0]["variants"]["nodes"], ["P1", "P1", "P2", "P2"]):
            v["media"] = {"nodes": [{"id": m}]}
        run(main_store(), pak, apply=True)
        self.assertEqual([n for n, _ in pak.calls if n in ("fileUpdate", "productReorderMedia")], [])

    def test_option_names_spelled_like_main_and_prices_and_status_untouched(self):
        pak = pak_store(media=("P1", "P2", "P3"))
        run(main_store(), pak, apply=True)
        renamed = {u["name"] for call in pak.mutations("productOptionUpdate") for u in call["u"] or []}
        self.assertEqual(renamed, {"Black", "Olive"})
        text = json.dumps(pak.calls)
        self.assertNotIn('"price"', text)
        self.assertNotIn('"status"', text)

    def test_missing_size_added_at_the_pak_price(self):
        main = main_store()
        p = main.data["products"][0]
        p["variants"]["nodes"].append({**p["variants"]["nodes"][0], "id": "mv9", "sku": "LC-1-9", "title": "Black / 56",
                                       "selectedOptions": [{"name": "Color", "value": "Black"}, {"name": "Size", "value": "56"}]})
        pak = pak_store(media=("P1", "P2", "P3"))
        run(main, pak, apply=True)
        created = pak.mutations("productVariantsBulkCreate")[0]["v"]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["price"], "25000.00")
        self.assertEqual(created[0]["optionValues"], [{"optionName": "Color", "name": "Black"}, {"optionName": "Size", "name": "56"}])

    def test_numbered_import_copy_matches(self):
        pak = pak_store(media=("P1", "P2", "P3"))
        for v in pak.data["products"][0]["variants"]["nodes"]:
            v["selectedOptions"][0]["value"] = v["selectedOptions"][0]["value"].replace("olive", "olive-1")
        pak.data["products"][0]["options"][0]["optionValues"][1]["name"] = "olive-1"
        run(main_store(), pak, apply=True)
        self.assertEqual(pak.mutations("productVariantsBulkCreate"), [])
        renamed = {u["name"] for call in pak.mutations("productOptionUpdate") for u in call["u"] or []}
        self.assertEqual(renamed, {"Black", "Olive"})

    def test_different_variants_only_reported_unless_replacing(self):
        def stores():
            pak = pak_store(media=("P1", "P2", "P3"), variants=[{"id": "pd", "sku": "", "options": {"Title": "Default Title"}, "price": "3000.00"}])
            pak.data["products"][0]["variants"]["nodes"][0]["title"] = "Default Title"
            return pak
        pak = stores()
        rows = run(main_store(), pak, apply=True)
        self.assertEqual(pak.mutations("productVariantsBulkCreate"), [])
        self.assertTrue(any(r[0] == "Variants differ" and r[2] == "Problem" for r in rows))
        pak = stores()
        tmp = tempfile.mkdtemp()
        report = Report(os.path.join(tmp, "r.csv"), "t", log=lambda *a: None)
        ContentSync(main_store(), pak, report, apply=True, log=lambda *a: None, wait=lambda s: None, replace_variants=True).run(("products",))
        made = pak.mutations("productSet")[0]
        self.assertEqual([o["name"] for o in made["p"]["productOptions"]], ["Color", "Size"])
        self.assertEqual((len(made["p"]["variants"]), {v["price"] for v in made["p"]["variants"]}), (4, {"3000.00"}))
        # colours then point at the right images on the new variants
        links = {x["mediaId"] for call in pak.mutations("productVariantsBulkUpdate") for x in call["v"] if "mediaId" in x}
        self.assertEqual(links, {"P1", "P2"})

    def test_extra_pak_variant_listed_not_deleted(self):
        pak = pak_store(media=("P1", "P2", "P3"))
        pak.data["products"][0]["variants"]["nodes"].append({**pak.data["products"][0]["variants"]["nodes"][0], "id": "pv9", "sku": "PK-ONLY", "title": "black / 60",
                                                             "selectedOptions": [{"name": "Color", "value": "black"}, {"name": "Size", "value": "60"}]})
        rows = run(main_store(), pak, apply=True)
        self.assertTrue(any(r[0] == "Variant" and r[2] == "Only in LCM Pak" and "60" in r[3] for r in rows))
        self.assertNotIn("productVariantsBulkDelete", [n for n, _ in pak.calls])

    def test_new_product_created_as_draft_with_price_zero_and_images(self):
        pak = pak_store()
        pak.data["products"] = []
        rows = run(main_store(), pak, apply=True)
        made = pak.mutations("productSet")[0]["p"]
        self.assertEqual(made["status"], "DRAFT")
        self.assertEqual({v["price"] for v in made["variants"]}, {"0.00"})
        self.assertEqual(made["handle"], "stone-abaya")
        added = [f["id"] for call in pak.mutations("fileUpdate") for f in call["f"] if f.get("referencesToAdd")]
        self.assertEqual(added, ["P1", "P2", "P3"])
        self.assertTrue(any(r[2] == "Created" and "Draft" in r[3] for r in rows))

    def test_articles_created_and_edited(self):
        main = FakeShop("International", {"blogs": [{"id": "B1", "handle": "news", "title": "Journal", "templateSuffix": None}],
                                          "articles": {"B1": [
                                              {"id": "A1", "handle": "new-story", "title": "New story", "body": "<p>Hi</p>", "summary": "", "tags": ["News"], "isPublished": True, "templateSuffix": None, "author": {"name": "LC"}, "image": None},
                                              {"id": "A2", "handle": "old-story", "title": "Old story (edited)", "body": "<p>New text</p>", "summary": "", "tags": [], "isPublished": True, "templateSuffix": None, "author": {"name": "LC"}, "image": None}]}})
        pak = FakeShop("LCM Pak", {"blogs": [{"id": "B9", "handle": "news", "title": "Journal", "templateSuffix": None}],
                                   "articles": {"B9": [{"id": "A9", "handle": "old-story", "title": "Old story", "body": "<p>Old text</p>", "summary": "", "tags": [], "isPublished": True, "templateSuffix": None, "author": {"name": "LC"}, "image": None}]}})
        run(main, pak, apply=True, parts=("blogs",))
        self.assertEqual(pak.mutations("articleCreate")[0]["a"]["handle"], "new-story")
        update = pak.mutations("articleUpdate")[0]
        self.assertEqual(update["id"], "A9")
        self.assertEqual(set(update["a"]), {"title", "body"})


if __name__ == "__main__":
    unittest.main()


class EverythingTests(unittest.TestCase):
    def stores(self):
        main, pak = main_store(), pak_store()
        coll = {"id": "C1", "handle": "abayas", "title": "Abayas", "descriptionHtml": "<p>All</p>", "sortOrder": "MANUAL", "templateSuffix": None,
                "seo": {"title": None, "description": None}, "image": None, "ruleSet": None, "metafields": {"nodes": []}}
        main.data.update({"collections": [coll], "members": {"C1": ["stone-abaya"]},
                          "pages": [{"id": "G1", "handle": "about", "title": "About us", "body": "<p>New</p>", "isPublished": True, "templateSuffix": None}],
                          "menus": [{"id": "N1", "handle": "main-menu", "title": "Main", "items": [{"title": "Abayas", "type": "COLLECTION", "url": "/collections/abayas", "resourceId": "C1", "tags": [], "items": []}]}],
                          "urlRedirects": [{"id": "R1", "path": "/old", "target": "/collections/abayas"}],
                          "metafieldDefinitions": [{"name": "Fitting", "namespace": "custom", "key": "fitting", "description": "", "pinnedPosition": 1, "type": {"name": "file_reference"}, "validations": []}],
                          "blogs": []})
        pak.data.update({"collections": [{**coll, "id": "C9", "title": "abayas"}], "members": {"C9": []},
                         "pages": [{"id": "G9", "handle": "about", "title": "About us", "body": "<p>Old</p>", "isPublished": True, "templateSuffix": None}],
                         "menus": [], "urlRedirects": [{"id": "R9", "path": "/old", "target": "/collections/old"}], "blogs": []})
        return main, pak

    def test_every_part_runs_in_test_mode_and_changes_nothing(self):
        main, pak = self.stores()
        rows = run(main, pak, apply=False, parts=("files", "definitions", "products", "collections", "pages", "blogs", "menus", "redirects"))
        self.assertEqual(pak.calls, [])
        self.assertFalse([r for r in rows if r[2] == "Failed"], rows)

    def test_every_part_applies(self):
        main, pak = self.stores()
        rows = run(main, pak, apply=True, parts=("files", "definitions", "products", "collections", "pages", "blogs", "menus", "redirects"))
        self.assertFalse([r for r in rows if r[2] == "Failed"], rows)
        made = {n for n, _ in pak.calls}
        for expected in ("metafieldDefinitionCreate", "metafieldDefinitionPin", "collectionUpdate", "collectionAddProducts", "pageUpdate", "menuCreate", "urlRedirectUpdate"):
            self.assertIn(expected, made)
        self.assertEqual(pak.mutations("collectionUpdate")[0]["c"]["title"], "Abayas")
        self.assertEqual(pak.mutations("pageUpdate")[0]["p"], {"body": "<p>New</p>"})


class HyphenTests(unittest.TestCase):
    def test_hyphenated_pak_colours_match_and_are_renamed_not_duplicated(self):
        pak = pak_store(media=("P1", "P2", "P3"), variants=[
            {"id": f"pv{i}", "sku": f"PK-{i}", "options": {"Color": c, "Size": s}, "price": "5000.00"}
            for i, (c, s) in enumerate([("black", "52"), ("black", "54"), ("olive", "52"), ("olive", "54")])])
        main = main_store()
        for v in main.data["products"][0]["variants"]["nodes"]:  # main: "Mustard Gold"; Pak: "mustard-gold"
            v["selectedOptions"][0]["value"] = v["selectedOptions"][0]["value"].replace("Olive", "Mustard Gold")
        main.data["products"][0]["options"][0]["optionValues"][1]["name"] = "Mustard Gold"
        for v in pak.data["products"][0]["variants"]["nodes"]:
            v["selectedOptions"][0]["value"] = v["selectedOptions"][0]["value"].replace("olive", "mustard-gold")
        pak.data["products"][0]["options"][0]["optionValues"][1]["name"] = "mustard-gold"
        rows = run(main, pak, apply=True)
        self.assertEqual(pak.mutations("productVariantsBulkCreate"), [])
        renamed = {u["name"] for call in pak.mutations("productOptionUpdate") for u in call["u"] or []}
        self.assertEqual(renamed, {"Black", "Mustard Gold"})
        self.assertFalse([r for r in rows if r[0] == "Variant"])
        skus = {x["id"]: x["inventoryItem"]["sku"] for call in pak.mutations("productVariantsBulkUpdate") for x in call["v"] if "inventoryItem" in x}
        self.assertEqual(skus, {"pv0": "LC-1-0", "pv1": "LC-1-1", "pv2": "LC-1-2", "pv3": "LC-1-3"})


class ReplaceTests(unittest.TestCase):
    def test_replace_adds_main_variants_then_deletes_old_ones(self):
        pak = pak_store(media=("P1", "P2", "P3"), variants=[{"id": f"px{i}", "sku": "", "options": {"Color": f"Variant-{i}", "Size": "52"}, "price": "4000.00"} for i in (1, 2)])
        report = Report(os.path.join(tempfile.mkdtemp(), "r.csv"), "t", log=lambda *a: None)
        ContentSync(main_store(), pak, report, apply=True, log=lambda *a: None, wait=lambda s: None, replace_variants=True).run(("products",))
        made = pak.mutations("productSet")[0]["p"]
        self.assertEqual(len(made["variants"]), 4)
        self.assertFalse(any("id" in v for v in made["variants"]))  # Variant-1 / Variant-2 are not kept
        self.assertEqual({v["price"] for v in made["variants"]}, {"4000.00"})


class FileNameTests(unittest.TestCase):
    def test_a_file_shopify_saved_under_a_new_name_is_not_copied_again(self):
        pak = pak_store(media=("P1", "P2", "P3"), files=[image("P1", "black-front_0a1b2c3d-1111-2222-3333-444455556666.jpg"),
                                                         image("P2", "olive-front.jpg"), image("P3", "detail.jpg")])
        rows = run(main_store(), pak, apply=False, parts=("files", "products"))
        self.assertFalse([r for r in rows if r[0] == "File"])
        self.assertFalse([r for r in rows if "images replaced" in r[3] or "copied first" in r[3]])

    def test_a_png_shopify_saved_as_jpg_is_not_copied_again(self):
        main = main_store()
        main.data["files"][2] = image("M3", "detail.png")
        pak = pak_store(media=("P1", "P2", "P3"), files=[image("P1", "black-front.jpg"), image("P2", "olive-front.jpg"),
                                                         image("P3", "detail_0a1b2c3d-1111-2222-3333-444455556666.jpg")])
        rows = run(main, pak, apply=False, parts=("files", "products"))
        self.assertFalse([r for r in rows if r[0] == "File"])
