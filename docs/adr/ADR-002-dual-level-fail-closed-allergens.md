# ADR-002: Dual-Level, Fail-Closed Allergen Safety

- **Status:** Accepted
- **Date:** 2026-12-23
- **Decision scope:** Allergen-constrained recipe and product eligibility
- **Related:** [Domain model](../domain_model.md), [MVP 1B migration](../../database/migrations/0002_mvp1b.sql), [Allergen service](../../backend/app/services/allergens.py), [RAG service](../../backend/app/services/rag.py)

## Context

An ingredient declaration and a packaged product label describe different risks. An ingredient may be free of an allergen while a particular product has factory cross-contact, and a product label may contradict the canonical ingredient record. Missing data is also common: absence of an allergen declaration is not evidence that a product is safe.

The system must protect customers with a declared allergen constraint before recipes or concrete product choices reach the user or an LLM. It must do so without inventing allergen presence when the evidence is merely incomplete.

## Decision

For each active household allergen constraint, evaluate both canonical ingredient declarations and, when a concrete SKU is selected or mapped, product-level declarations. Apply deterministic filtering before returning an eligible recipe or product to a user or model.

Use five explicit states:

| State | Meaning | Eligible for a household constrained on this allergen? |
| :--- | :--- | :--- |
| `SAFE_VERIFIED` | Required ingredient declarations are verified `free_of`; when a concrete SKU is involved, its product declaration is also verified `free_of`. | Yes |
| `BLOCKED_CONTAINS` | An ingredient or product declaration says `contains`. | No |
| `BLOCKED_TRACE` | An ingredient or product declaration says `may_contain`. | No |
| `UNKNOWN` | Required evidence is missing or a `free_of` declaration is unverified. | No |
| `CONFLICT` | A verified ingredient-level `contains` declaration conflicts with a verified product-level `free_of` declaration. | No, until reviewed |

The following rules are mandatory:

- A missing declaration or unverified `free_of` declaration is `UNKNOWN`; it is never `SAFE_VERIFIED` for a constrained household.
- `UNKNOWN` must not be presented as proof that the item contains the allergen. Use an honest notice such as `غير مؤكد خلوه من الحليب`.
- `contains` and `may_contain` remain blocking declarations even when the declaration's verification flag is false. Verification is required to establish `free_of` safety.
- A recipe is eligible for a constrained allergen only when every required ingredient is `SAFE_VERIFIED`; if a selected or mapped SKU is part of the decision, that SKU must also be `SAFE_VERIFIED`. Optional ingredients do not determine recipe safety. A recipe with no required ingredients is `UNKNOWN`.
- Household-wide and selected-member plans use the applicable household safety union when determining active allergen constraints.
- Preferences, ranking, budget, and LLM explanations cannot override an allergen result.
- A household without an active constraint for allergen `A` is not excluded from a result merely because its declaration for `A` is `UNKNOWN`.

## Enforcement boundary

SQL hard filtering is the authoritative eligibility boundary; deterministic application checks may repeat the same predicate as defense in depth. The LLM may explain eligible results, but it must not infer missing allergen metadata or turn `UNKNOWN` into safe. An application-only product check does not satisfy the required SQL hard filter.

Ingredient-level filtering must be applied to recipe candidates before they can reach the model. Product-level filtering must be applied whenever an actual product or SKU is part of a recommendation, comparison, substitution, or fulfillment decision. A path that cannot establish the necessary SKU-level evidence for a constrained user must fail closed and return no safe product claim.

## Alternatives considered

### Treat missing declarations as safe

Rejected because missing data would silently expose constrained users to an unknown risk.

### Treat every unknown as confirmed allergen presence

Rejected because it makes a false factual claim. The system must distinguish an unverified item from one known to contain an allergen while excluding both from constrained recommendations.

### Check only canonical ingredients

Rejected because manufacturer labels and factory cross-contact can add product-level risk not represented by a canonical ingredient.

### Ask the LLM to decide from recipe text or package descriptions

Rejected because free-text interpretation cannot provide a deterministic, auditable safety gate and may infer facts absent from the source data.

## Consequences

### Benefits

- Unknown evidence cannot be mistaken for verified safety.
- Product-level cross-contact can block an otherwise safe canonical ingredient.
- User-facing notices distinguish known presence, trace risk, conflicting evidence, and missing evidence.
- The eligibility decision is deterministic and can be tested independently of personalization or model output.

### Costs and constraints

- Constrained users may receive fewer results until product and ingredient metadata is reviewed.
- The catalog needs provenance and verification workflows for `free_of` declarations.
- Every product recommendation, substitution, and fulfillment path must carry enough SKU identity to apply product-level checks.
- SQL and application classifiers must share the same truth table; divergence is a release-blocking defect.

## Verification requirements

Before a safety-sensitive release:

1. Test the complete truth table across ingredient and product declarations, including missing rows, unverified `free_of`, `contains`, `may_contain`, verified conflict, and all-safe inputs.
2. Verify recipe aggregation across multiple required ingredients, optional ingredients, and recipes with no required ingredients.
3. Verify household-wide and selected-member constraint scope.
4. Verify a product-level `may_contain` declaration blocks a selected SKU even when its ingredient is verified `free_of`.
5. Verify no constrained result outside `SAFE_VERIFIED` reaches the LLM or customer response, and verify `UNKNOWN` notices do not claim confirmed presence.
6. Run database-backed tests for the SQL and RLS path as well as unit tests for the service path. Test with application roles, not only a database owner.
7. Compare the SQL classifier, recipe aggregate, and Python service truth tables; any mismatch blocks release.

## Current implementation status

The repository implements the five-state pair classifier in `backend/app/services/allergens.py` and defines `public.fn_classify_allergen_pair` in `database/migrations/0002_mvp1b.sql`. The RAG service calls `public.fn_evaluate_recipe_allergen` for ingredient-level recipe filtering. When `explicit_sku_by_ingredient` is supplied, it also loads product declarations and applies the Python dual-level classifier before returning eligible recipes. The allergen and RAG test modules cover the classifier matrix, household union, honest `UNKNOWN` notices, and an explicit-SKU trace case.

**The end-to-end dual-level SQL guarantee is not complete in the current repository.** `public.fn_evaluate_recipe_allergen` aggregates `ingredient_allergens` only; it does not join `product_allergens` or call `fn_classify_allergen_pair`. The product-level check in `rag.py` runs only when an explicit SKU mapping is provided. Therefore, current evidence does not establish that every product or recipe path is protected by dual-level SQL filtering. Keep implementation status partial until product-level checks are wired into all relevant paths and database-backed tests prove the fail-closed behavior.

This ADR records the accepted safety policy. It does not claim that the policy is fully enforced in every deployed environment.

## References

- [Domain model: allergen safety invariants](../domain_model.md)
- [Allergen SQL definitions](../../database/migrations/0002_mvp1b.sql)
- [Deterministic allergen classifier](../../backend/app/services/allergens.py)
- [Recipe retrieval enforcement](../../backend/app/services/rag.py)
- [Allergen unit tests](../../backend/tests/test_allergens.py)
- [RAG tests](../../backend/tests/test_rag.py)
