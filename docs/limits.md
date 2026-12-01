# More limits

The rest of the README's limits. Back to the [README](../README.md#limits).

- A page repeated whole by a paged source is detected. Pages that overlap are not. A resumed REST or SOAP run starts at the page of its checkpoint. It needs the API to keep its order between two runs (the scraper never resumes by position): [feeds](feeds.md#paged-sources).
- A secret in a URL parameter whose name does not say so (`?k=...`) stays in the stored source name. Hiding every query value would merge two sources into one checkpoint. It is taken out of every message ([feeds](feeds.md#secrets)).
- Search on the database backend does not fold accents. Meilisearch does.
- Fitment is a small sample table in ACES style (year, make, model, submodel, engine, position). It is not the VCdb.
- The brands, aliases, prefixes and zero rules are generated for the sample. The structure is realistic, the content is not any manufacturer's.
- The part number rules remove every dot and slash, which loses information in a catalog where those are meaningful. A change to the rules does not re match old rows.
- Matching never fuzzes a number: a typo and a renumbered part both appear as a new part or a review item.
- No typo tolerance in search, for numbers or for words.
- The API has no authentication and is read only. Costs are USD cents only.
- The REST adapter expects offset pagination and `{"items"}` with an optional `"total"`. The SOAP adapter expects a `GetCatalogPage(offset, limit)` operation.
- The X12 reader is a stated subset, not tested against any partner ([EDI](edi.md)).
