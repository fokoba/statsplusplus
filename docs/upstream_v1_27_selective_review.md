# Upstream v1.27 integration notes

Reviewed upstream release `v1.27.0`, commit
`4c6fbdb2819331660cb1cce02e80124db0f69d94`.

Selected updates:

- API authentication uses Bearer headers, with explicit authentication-error
  handling and compatibility with the existing cookie fallback.
- Transient server errors receive bounded retries that respect render pacing.
  Ratings-update responses now produce a specific, actionable refresh message.
- Player statistics requests support repeated year and league parameters in
  batches of at most 25. Refreshes batch recent and historical statistics and
  retrieve game history incrementally from the most recent played date.
- Historical team totals can be populated from stored player statistics without
  repeated historical team-stat renders. Existing authoritative rows are kept.

Additional compatibility safeguards validate minor-league attribution before
writing combined responses and fall back to individual league requests when
necessary. CSV payloads remain data even when names contain status keywords.

Current-organization contract attribution, league-relative contract filtering,
and perpetual-arbitration free-agent handling were already implemented.

The upstream evaluation migration, calibration changes, automatic token rotation,
live draft-pool replacement, finances ingestion and historical-ratings backfill
command were not included in this selective integration. Custom evaluation
formulas and the independently versioned stock-model comparison are preserved.
The stock comparison remains explicitly pinned to v1.25.0; this integration does
not relabel it as v1.27.0.

Validation covers API retry budgets and error handling, authentication
compatibility, batching, attribution, historical aggregation, incremental game
history and existing refresh-completion safeguards. A read-only live check
compares batched and separate API responses. Integration tests use disposable
databases and mocked network responses.
