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
- A delisting rests on one snapshot per supplier. A supplier that sends two full feeds at once (brakes in one file, filters in another) must not be flagged. A feed that is truncated but reads cleanly is only caught when it would delist more than half the listings. A file cut inside a quote, or short of the header's fields in its last row, is a partial run.
- Known limit, not fixed. An index rebuild can crash between the swap and the deletion of the staging index. If it is then resumed, the old index can be put back live. The sync cannot repair it, because it only sends parts whose version is behind. The cure is `rebuild_search_index --restart`.
- Scraper, not fixed: `rowspan` in a product table, and a price cell with two bare whole amounts split by one space and no currency sign (`12 345` reads as one price, and `$20 $15` is refused). A body that trickles bytes is bounded per socket read and not in total. A SOCKS proxy was only tried against a refused connection, never a working one.
- The MongoDB copy has its own limits: [docstore](docstore.md#limits).
- WFS stock alerts: expiry dates come from the seller's lot sheet, and several report assumptions are unconfirmed against a real account. Details are in [wfs-alerts](wfs-alerts.md#limits).
- Wholesale analyzer: sales figures are inputs, not estimated. Storage, oversize and return fees are not modelled. Titles are compared in English and units are not converted (`473 ml` against `16 fl oz` goes to a person or is no match). Details are in [wholesale](wholesale.md).

## What was hard, moved from the README

- **A guard that did nothing.** One mutant survived. The guard it removed was redundant with the line after it (`indexed_version` is set to the version that was sent, so a part edited mid send stays behind anyway). The dead condition was removed and a mutant for the real defect was added.
