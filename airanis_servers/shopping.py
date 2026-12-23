"""Shopping lists: add by voice or chat, check off, scan a product's barcode, remember what is usually bought.
`python -m airanis_servers.shopping` (SHOPPING_MCP_PORT, default 8422).

Keeps nothing itself: the lists are documents of the store and the purchases a memory, through the harness
(airanis_mcp.Data). The harness must allow it: `data = true` in [mcp.shopping]. With SHOPPING_GROUP (e.g. "family"),
the members of that group share their lists; the others have their own.

Barcodes: scan_product asks the person's app to open its scanner; the code comes back in their next message and
add_barcode looks the product up in Open Food Facts (SHOPPING_PRODUCTS_URL, empty to never call out), then keeps the
name, so the next scan of the same product needs no network.
"""
from __future__ import annotations

import os
import re
import time
import unicodedata
import uuid
from typing import Annotated

from airanis_mcp import Data, McpService, tool

from .common import LANG, client, say

PRODUCTS_URL = os.environ.get("SHOPPING_PRODUCTS_URL", "https://world.openfoodfacts.org/api/v2/product/{code}.json")
GROUP = os.environ.get("SHOPPING_GROUP", "")
MAX_ITEMS = 300


def key(text: str) -> str:
    """For matching "Lait" with "lait " or "pâtes" with "pates"."""
    t = unicodedata.normalize("NFKD", text.strip().lower())
    return re.sub(r"\s+", " ", "".join(c for c in t if not unicodedata.combining(c)))


def list_id(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", key(name)).strip("-")[:60] or "main"


class Shopping(McpService):
    name = "shopping"
    instructions = "Shopping lists of the household: add, check off, scan a product, usual purchases."
    port = 8422

    # -- where the lists are -----------------------------------------------------------------------------------

    @staticmethod
    def _data(grant: str) -> tuple[Data, str]:
        data = Data(grant)
        if not data.available:
            raise PermissionError(say("Shopping lists need a signed-in person and a harness that lets this server keep data.",
                                      "Les listes de courses demandent une personne connectée et un harness qui permet à ce serveur de garder des données."))
        return data, GROUP if GROUP and GROUP in data.groups else ""

    @staticmethod
    def _default_name() -> str:
        return say("Shopping", "Courses")

    def _load(self, data: Data, group: str, name: str) -> dict:
        name = name.strip() or self._default_name()
        return data.get("list", list_id(name), group) or {"name": name, "items": []}

    @staticmethod
    def _save(data: Data, group: str, lst: dict) -> None:
        lst["items"] = lst.get("items", [])[-MAX_ITEMS:]
        data.save("list", list_id(lst["name"]), lst, group)

    @staticmethod
    def _show(lst: dict) -> str:
        items = lst.get("items") or []
        if not items:
            return say(f"The list \"{lst['name']}\" is empty.", f"La liste « {lst['name']} » est vide.")
        return f"{lst['name']} ({len(items)}):\n" + "\n".join(f"- {i['text']}" for i in items)

    # -- tools -------------------------------------------------------------------------------------------------

    @tool
    def show_list(self, list_name: Annotated[str, "Name of the list (default: the main shopping list)"] = "",
                  airanis_data: str = "") -> str:
        """What is on a shopping list."""
        data, group = self._data(airanis_data)
        return self._show(self._load(data, group, list_name))

    @tool
    def lists(self, airanis_data: str = "") -> str:
        """The shopping lists there are, with how many items each has."""
        data, group = self._data(airanis_data)
        found = data.list("list", group)
        if not found:
            return say("No list yet.", "Aucune liste pour l'instant.")
        return "\n".join(f"- {d.get('name', d.get('id'))} ({len(d.get('items') or [])})" for d in found)

    @tool
    def add_items(self, items: Annotated[list[str], "Items, each as said, with its quantity if any (\"2 l of milk\")"],
                  list_name: Annotated[str, "Name of the list (default: the main shopping list)"] = "",
                  airanis_data: str = "") -> str:
        """Add items to a shopping list (an item already there is not added twice)."""
        data, group = self._data(airanis_data)
        lst = self._load(data, group, list_name)
        have = {key(i["text"]) for i in lst["items"]}
        added = []
        for text in (t.strip()[:120] for t in items if t and t.strip()):
            if key(text) not in have:
                lst["items"].append({"id": uuid.uuid4().hex[:10], "text": text, "addedAt": int(time.time() * 1000)})
                have.add(key(text))
                added.append(text)
        self._save(data, group, lst)
        head = say(f"Added: {', '.join(added)}.", f"Ajouté : {', '.join(added)}.") if added else \
            say("Already on the list.", "Déjà sur la liste.")
        return head + "\n\n" + self._show(lst)

    @tool
    def remove_items(self, items: Annotated[list[str], "Items to take off, as they are on the list or close to it"],
                     bought: Annotated[bool, "True when they were bought (remembered as usual purchases), false when "
                                             "they are just no longer needed"] = True,
                     list_name: Annotated[str, "Name of the list (default: the main shopping list)"] = "",
                     airanis_data: str = "") -> str:
        """Take items off a shopping list: bought, or no longer needed."""
        data, group = self._data(airanis_data)
        lst = self._load(data, group, list_name)
        gone, missing = [], []
        for wanted in (key(t) for t in items if t and t.strip()):
            match = next((i for i in lst["items"] if key(i["text"]) == wanted), None) or \
                next((i for i in lst["items"] if wanted in key(i["text"]) or key(i["text"]) in wanted), None)
            if match is None:
                missing.append(wanted)
                continue
            lst["items"].remove(match)
            gone.append(match["text"])
        self._save(data, group, lst)
        if bought and gone:
            day = time.strftime("%Y-%m-%d")
            for text in gone:
                try:
                    data.remember(say(f"Bought {text} ({day})", f"Acheté {text} ({day})"), group)
                except Exception:
                    pass                                      # the list matters more than the habit
        out = say(f"Taken off: {', '.join(gone)}.", f"Retiré : {', '.join(gone)}.") if gone else ""
        if missing:
            out += (" " if out else "") + say(f"Not on the list: {', '.join(missing)}.", f"Pas sur la liste : {', '.join(missing)}.")
        return out + "\n\n" + self._show(lst)

    @tool
    def clear_list(self, list_name: Annotated[str, "Name of the list (default: the main shopping list)"] = "",
                   airanis_data: str = "") -> str:
        """Empty a shopping list (after the shopping, when everything was bought or is no longer needed)."""
        data, group = self._data(airanis_data)
        lst = self._load(data, group, list_name)
        n = len(lst["items"])
        lst["items"] = []
        self._save(data, group, lst)
        return say(f"Emptied \"{lst['name']}\" ({n} items).", f"Liste « {lst['name']} » vidée ({n} articles).")

    @tool
    def usual_items(self, query: Annotated[str, "What to look for (\"breakfast\", \"cleaning\"…); empty: anything"] = "",
                    airanis_data: str = "") -> str:
        """Things usually bought, from past shopping: to suggest what to add."""
        data, group = self._data(airanis_data)
        found = data.recall(query or say("usual shopping", "courses habituelles"), 15, group)
        return "\n".join(f"- {t}" for t in found) if found else say("Nothing remembered yet.", "Rien de retenu pour l'instant.")

    @tool
    def scan_product(self, list_name: Annotated[str, "List to add the product to (default: the main one)"] = "") -> str:
        """Open the person's barcode scanner to add a product by its code (when they want to scan something)."""
        return self.ask("barcode", say("the product's barcode", "le code-barres du produit"),
                        say(f"After the scan, call add_barcode with the code{f' and list_name={list_name!r}' if list_name else ''}.",
                            f"Après le scan, appelle add_barcode avec le code{f' et list_name={list_name!r}' if list_name else ''}."))

    @tool
    def photograph_list(self) -> str:
        """Open the person's camera to photograph a written list, a recipe or a cupboard; then add what it shows
        with add_items."""
        return self.ask("photo", say("the list or the recipe", "la liste ou la recette"),
                        say("Read the picture of the next message, then add its items with add_items.",
                            "Lis la photo du prochain message, puis ajoute ses articles avec add_items."))

    @tool
    def add_barcode(self, code: Annotated[str, "The barcode's digits (EAN-13, UPC…)"],
                    list_name: Annotated[str, "Name of the list (default: the main shopping list)"] = "",
                    airanis_data: str = "") -> str:
        """Add a product to a shopping list from its barcode (after a scan)."""
        code = re.sub(r"\D", "", code)
        if not 6 <= len(code) <= 14:
            return say("That is not a barcode.", "Ce n'est pas un code-barres.")
        data, group = self._data(airanis_data)
        known = data.get("product", code, group)
        name = (known or {}).get("name") or self._lookup(code)
        if not name:
            return say(f"Unknown product ({code}): ask the person what it is, then add it with add_items.",
                       f"Produit inconnu ({code}) : demande à la personne ce que c'est, puis ajoute-le avec add_items.")
        if not known:
            data.save("product", code, {"name": name, "code": code}, group)
        return self.add_items([name], list_name, airanis_data)

    @staticmethod
    def _lookup(code: str) -> str:
        if not PRODUCTS_URL:
            return ""
        try:
            with client(10) as http:
                r = http.get(PRODUCTS_URL.format(code=code),
                             params={"fields": f"product_name,product_name_{LANG},brands,quantity"})
            p = (r.json() or {}).get("product") or {} if r.status_code == 200 else {}
        except Exception:
            return ""
        name = (p.get(f"product_name_{LANG}") or p.get("product_name") or "").strip()
        if not name:
            return ""
        brand = (p.get("brands") or "").split(",")[0].strip()
        return " ".join(x for x in (name, brand, (p.get("quantity") or "").strip()) if x)[:120]


if __name__ == "__main__":
    Shopping().run()
