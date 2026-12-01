# Plan: ERP phase E3a · erp-catalog, one word apart is never an alias

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp2a/spec.md` (R-C14, decisions E-D025 and E-D058, already written).
Earlier plans: `docs/plan-erp-catalog.md`, `-2.md` and `-3.md` (all merged; part 3 is PR #108). Written by the
coordinator from the owner's decision of 2026-12-01.

Runs now (part 3 is merged) and before E3b. Lane setup: the `catalog` lane (worktree
`~/WorkspaceMaku/Development/invoice-bot-wt/catalog`,
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_catalog_test`), on a new branch
`erp/catalog-oneword` from the updated `main`. Run it with the path: `/next docs/plan-erp-catalog-oneword.md`. Never
touch the live bot, its database, its secrets or a deploy script. No test reaches the network. Synthetic product names
only. No migration.

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E3a: one word apart is never
an alias", merge on `pr-ready` 0). No roadmap edit.

The rule (R-C14, E-D058): two merge keys in which each has a brand-item word the other lacks are never an alias,
whatever the score; they give a `similar` doubt when the score reaches the doubt band. A word is lacking only when no
word among the other key's own words (the words it does not share) has a character ratio with it of at least
`word_threshold` (default 0.9). Ratios on today's normaliser: `ACEITE`/`AGUA` 0.20, `MENTA`/`MANI` 0.44,
`PRIMOR`/`PRIMER` 0.83 (lacking: a doubt), `MENTA`/`MENTAS` 0.91, `INGLES`/`INGLESA` 0.92 (close: still an alias).
The strict-subset rule stays as it is.

## Step 1: The setting `word_threshold` `[worker]`

Files: `src/invoicebot/modules/catalog/settings.py`, `tests/unit/test_catalog_settings_ruc.py`,
`config/erp.example.yaml`, `docs/runbook.md`.

1. `CatalogSettings` gains `word_threshold: float = 0.9` after `doubt_threshold`; the class docstring names it. A
   second check: `0 < word_threshold <= 1`, else `ValueError("word_threshold must satisfy 0 < word_threshold <= 1")`.
   The existing threshold check is unchanged.
2. `config/erp.example.yaml`: under the commented `doubt_threshold` lines, `#   # E-D058: two words at least this
   close (character ratio, 0-1) count as the same word.` and `#   word_threshold: 0.9`.
3. `docs/runbook.md`, the "Matcher settings (E-D025)" line: add `word_threshold` (0.9), with the same meaning.
4. Cases: defaults → `word_threshold == 0.9`; `{"word_threshold": 0.85}` → 0.85; `0`, `-0.1` and `1.1` →
   `ValidationError` whose text names `word_threshold`; `1` → accepted.

Test: `uv run pytest -q tests/unit/test_catalog_settings_ruc.py`

## Step 2: The matcher never aliases two keys that each have their own word `[worker]`

Files: `src/invoicebot/modules/catalog/match.py`, `tests/unit/test_catalog_match.py`.

1. Next to `_is_word_subset` (`fuzz` is already imported):

   ```python
   def _has_own_words(a: MergeKey, b: MergeKey, word_threshold: float) -> bool:
       """Tell whether each key has a brand-item word with no close word in the other (E-D058)."""
       first, second = set(a.tokens) - set(b.tokens), set(b.tokens) - set(a.tokens)
       return _lacks(first, second, word_threshold) and _lacks(second, first, word_threshold)


   def _lacks(words: set[str], others: set[str], word_threshold: float) -> bool:
       """Tell whether one of ``words`` has no word in ``others`` at least ``word_threshold`` close."""
       return any(
           all(fuzz.ratio(word, other, processor=None) / _RATIO_SCALE < word_threshold for other in others)
           for word in words
       )
   ```

   `_lacks` of an empty `words` is False, so a key with no own word never triggers the rule.
2. `match` passes `settings.word_threshold` to `_rank_products`, which passes it to `_score_product`.
   `_ScoredProduct` gains `own_words: bool` after `word_subset`, documented like it: true when any of its aliases and
   the key each have an own word. `_score_product` sets `own_words=any(_has_own_words(key, alias, word_threshold) for
   alias in aliases)`. Like `word_subset`, it looks at every alias of the product while the score comes from the best
   one, so one far alias can block a close one: that fails safe (a doubt, never a wrong join).
3. `_can_be_alias` returns False when `product.word_subset or product.own_words`. `_doubts` and `_reason` are
   unchanged: such a product is a `similar` doubt once its score reaches `doubt_threshold`.
4. The module docstring cites R-C14 and E-D058.
5. Test changes. Every value below was measured with this rule on the current normaliser, and every other existing
   expectation in the file (and in the catalog's integration tests) stays as it is, also measured:
   - in `test_equally_scored_aliases_give_one_answer_in_any_order`, the row with `"Aceite Primer 1 L x12"` now
     expects `_doubt_only(DoubtCandidate(4, 0.9524, "similar"))` in both orders (`PRIMER` is 0.83 from `PRIMOR`);
   - new `test_oil_and_water_are_never_an_alias`: candidates `(_candidate(1, "Atún Florida Filete Grande en Aceite 170
     g x48"),)` and text `"Atún Florida Filete Grande en Agua 170 g x48"` → `_doubt_only(DoubtCandidate(1, 0.9111,
     "similar"))` (an alias before this step); `_match("Agua Primor 1 L x12")` →
     `_doubt_only(DoubtCandidate(4, 0.8, "similar"))`;
   - new `test_another_flavor_is_never_an_alias`: `_match("Galleta Casino Maní 43 g x6")` →
     `_doubt_only(DoubtCandidate(3, 0.9091, "similar"))` (an alias before);
   - new parametrized `test_a_misspelt_or_plural_word_is_still_an_alias`: `"Kola Inglés 2.25 L x6"` →
     `Match("alias", 2, 0.9767, ())`; `"Galleta Casino Mentas 43 g x6"` → `Match("alias", 3, 0.9825, ())`;
   - new `test_a_misspelt_brand_below_the_word_threshold_is_a_doubt`: `_match("Aceite Primer 1 L x12")` →
     `_doubt_only(DoubtCandidate(4, 0.9524, "similar"))`; with `CatalogSettings(word_threshold=0.8)` →
     `Match("alias", 4, 0.9524, ())`;
   - new `test_own_words_below_a_raised_doubt_band_give_no_doubt`: `"Galleta Casino Maní 43 g x6"` with
     `CatalogSettings(alias_threshold=0.97, doubt_threshold=0.95)` → `Match("new", None, 0.9091, ())`.
   Every new test's docstring starts with `R-C14` and names E-D058. If a value differs, stop and report it rather than
   editing the expectation.

Test: `uv run pytest -q tests/unit/test_catalog_match.py tests/integration/test_catalog_api.py tests/integration/test_catalog_product_new_channels.py && uv run mypy src`
