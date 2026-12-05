"""Bug2Eval data curator.

Turns authorized, completed functional regression records into a versioned,
deduplicated dataset in three separate stages:

* ``collect``  -- read-only ingest; originals copied byte-for-byte into an
  immutable, content-addressed ``raw/`` store with provenance.
* ``validate`` -- authorization/completion gates, content screen, normalization
  to a versioned schema, missing-evidence flags and content-hash dedupe.
* ``publish``  -- JSONL, CSV, metrics and a Markdown evidence report.

Ingested records are treated strictly as data. The curator never executes,
imports or evaluates ingested content and never writes to source locations.
"""

CURATED_SCHEMA_VERSION = "1.0"
CURATED_SCHEMA = "bug2eval-curated-record/" + CURATED_SCHEMA_VERSION
INPUT_SCHEMA = "bug2eval-regression-record/1"
COLLECTION_SCHEMA = "bug2eval-collection-entry/1"
