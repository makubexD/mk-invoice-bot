# Plan: a rename cannot take another product's name (owner question 65, option A)

"Cambiar nombre" refuses a name whose merge key another unmerged product (hidden ones too) already answers to. The
refusal names that product and offers "Unir". The question stays open, so another name can be typed. A name whose
key the product itself already has is allowed. A name with no brand or item word is never a clash. As built: no
"may merge" check on the button and no `compras` case, since only the Catálogo area opens these screens (R-C3).

## Step 1: the text and the spec `[worker]`

Files: `src/invoicebot/modules/catalog/texts_es.py`, `specs/erp/mvp2a/spec.md`, `docs/owner-questions.md`.

- `CA-175`: `Ya hay un producto con ese nombre: "{other}". Escribe otro nombre.`, with a sample for `other`.
- Spec: the CA-175 row, and one sentence in R-C16 saying what the first paragraph above says.
- Owner question 65 only: mark its section decided (A, 2026-12-20) and built, and its table row. The text is in
  "Mensajes", so it gets no `docs/copy-questions.md` entry (that file lists what is not built).

Test: `uv run pytest -q tests/unit/test_catalog_texts.py tests/unit/test_text_samples.py`

## Step 2: refuse the clash and offer the merge `[worker]`

Files: `src/invoicebot/modules/catalog/products.py`, `src/invoicebot/modules/catalog/screens_products.py`.

- `products.name_holder(conn, dictionary, key, *, besides)`: the lowest-id unmerged product with an alias of that
  key, keys rebuilt from the alias text as `candidates` does; `None` for an empty key, no holder, or when `besides`
  is one of the holders.
- `_typed_new_name` asks it before renaming. A holder gets `CA-175` with `record=product.name`,
  `other=holder.name` and the buttons "Unir" (`cat_prodclash_<holder id>`, only if `allowed(ctx.areas, "merge")`)
  and "Cancelar" (the card).
- Screen `prodclash` (right `merge`), only while the step is `prod_rename`, else the product list:
  `_ask_to_merge` keeping the holder. A hidden holder would hide the merged product, so then the card's product
  is kept.

Test: `uv run pytest -q tests/unit/test_catalog_screen_rights.py tests/integration/test_catalog_product_card_channels.py`

## Step 3: tests `[worker]`

Files: `tests/integration/test_catalog_product_card_channels.py`. Every case on both channels, docstring R-C16.

1. Renaming to the other product's name in another case: `CA-175` naming it, buttons "Unir" and "Cancelar",
   nothing renamed; then a free name typed gives `CA-172`.
2. "Unir" on the refusal: `CA-015` keeping the holder; confirming gives `CA-021` and the card product is merged.
3. Renaming to the product's own name in another case: `CA-172`.
4. A hidden holder is still refused, and "Unir" keeps the card's product.
5. An old "Unir" button from the refusal, pressed after the rename question is over, merges nothing.
6. A person of `compras` gets the refusal with only "Cancelar".
7. A name with only a size (`1 kg`) is accepted even when another product has such a name.

Test: `uv run pytest -q tests/integration/test_catalog_product_card_channels.py`
