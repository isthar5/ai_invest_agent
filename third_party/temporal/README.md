# Temporal provenance

- [VideoAgent](https://github.com/YueFan1014/VideoAgent/tree/42e1b70d947d4ae6ee627a3e9dda4898844e97b1), Apache-2.0 (VideoAgent.LICENSE). Modified database.py Objects / Segments / Objects_Segments schema for annual periods, disclosure cutoffs and evidence references in app/agent/temporal.py. Adapted tools.py interval semantics and reid.py constraint-first filtering. Reviewed tracking.py and segment_feature.py, no video processing included.
- [ByteTrack](https://github.com/FoundationVision/ByteTrack/tree/d1bf0191adff59bc8fcfeaa0b33d3d1642552a99), MIT (ByteTrack.LICENSE), Yifu Zhang. Extracted and formatted matching.py linear_assignment in app/agent/track_assignment.py. Adapted byte_tracker.py update and basetrack.py states in temporal.py. Second-pass matches are candidates only.

POST /api/workflow/research/temporal with X-Session-Id, runs (completed journal IDs), company, kind (metric/product/segment/project), names (source labels), start/end years, as_of (ISO date), operation (get_entity_history, compare_entity_states, search_temporal_evidence or trace_disclosure_versions). For versions use end as the fiscal year. TEMPORAL_DISCLOSURES optionally points to a local JSON object mapping exact source filenames to ISO disclosure dates. Missing dates are excluded. SQLite projections last one request and rely on the existing journal. Use python -m scripts.temporal_smoke --help for a read-only Qdrant comparison.

## T2

Omit names for discovery. A completed Journal run indexes on first use.
For Qdrant run python -m scripts.index_temporal --help and supply the API's journal
and session, then include its printed run key in runs. Repeat for each new report.
Set TEMPORAL_DISCLOSURES for sources without publication metadata. Missing dates
remain indexed but excluded from dated results. Relations require upstream event
metadata. No model training.

MIT sources reviewed (GitHub file revisions, in order).
- rapidfuzz/RapidFuzz src/rapidfuzz/{fuzz_py.py,process_py.py} 36b22176d1, 9abeda898c.
  Runtime dependency RapidFuzz 3.14.3, fuzz.ratio.
- moj-analytical-services/splink splink/internals/{blocking.py,comparison_library.py}
  3a106ceceb, 04e7d7e2b6. Adapted blocking and exact-before-similarity comparisons.
- dedupeio/dedupe dedupe/{blocking.py,predicates.py} 7365139e3d, 021822448c.
  Adapted multiple field predicates and normalization. No vendored framework code.
