# L1 ledger contract v1

The treatment-material notice is **28658** and the procedure list and relative-value tariff notice is **36723**. [Treatment-material notice family](https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000288936) · [Procedure list and tariff family](https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000288582)

## Schema

The exchange format is UTF-8 JSON with `schema_version: 1`. Use stable field names, sorted keys for canonical serialization, strict KST calendar dates in `YYYYMMDD`, and exact decimal strings with an explicit unit. Code text retains leading zeros and punctuation.

| Record | Required fields | Meaning |
| --- | --- | --- |
| Ledger | `feed_id`, `regime`, `scheme`, `scope`, `covered_until`, `editions` | One reviewed scope and one contiguous replay window. Optional `covered_from` is the inclusive bound and defaults to the first full edition’s effective date. `covered_until` is exclusive. Store gaps as boundaries between ledgers and document the evidence for each bound. |
| Edition | `id`, `notice`, `publisher`, `url`, `issued_date`, `effective_date`, `kind`, `sequence`, `parser_version`, `input_sha256`, `attachments`, `events` | A `full` edition seeds the checked scope. A `delta` edition supplies typed events. `sequence` is the contiguous reviewed issue order. Each attachment binds its original ordinal and SHA-256. The sample input fingerprint hashes the concatenated attachment digests in ordinal order. |
| Identity and code key | `regime`, `issuer`, `scheme`, `level`, `value`, `scope`, plus the segment’s `valid_from` and `valid_to` | The identity groups revisions. The code key adds the half-open operative interval `[valid_from, valid_to)`. The issuer identifies the code authority. The edition publisher identifies the authority behind that rendition. Encode facility, setting, service year and accounting unit in the identity scope when they distinguish assignments. |
| Event | `id`, `key`, `operation`, `evidence` | Optional `patch`, row-level `effective_date` with `effective_evidence`, same-day `order`, `baseline_suspended`, and correction fields `corrects` and `replacement`. A `new` event can additionally carry `replay_introduction` and `first_listing`. A `delete` event can carry an optional `disposition` with `value` (`급여 전환`, `비급여 전환` or `필수급여 전환`), `evidence`, the locator of the notice text that states where the deleted row went, and an optional `successor`, the key value of the row that the same text names as its replacement; replay returns it on the ended segment. Edition issue dates preserve the timeline of notices and row dates take precedence for replay. |
| Assignment | `name`, `value`, `evidence`, optional `unit`, `uncertainty` and `note` | An omitted field carries its previous value, original locator and note. A `note` has `text` and `evidence`, a nonempty list of distinct locators into any edition of the same ledger; it records a reviewed remark about the assigned value, such as other official texts that print a different value, without changing the value. Explicit JSON null with no uncertainty clears a field and retains the new locator. Use exact decimal strings and explicit units such as `"822220"` with `KRW`, `"8.50"` with `points`, and `"40.5"` with `percent`. Coverage category, payment method and amount availability can be recorded independently. |
| Locator | `edition_id`, `attachment`, `sha256`, `table`, `row` | The edition provides the notice and public source URL. Sheet, column and physical page are available where relevant. Rows, columns and pages are 1-based. A nested member carries its path and SHA-256. |
| Replay segment | `key`, `event_id`, `status`, `evidence`, `effective_evidence`, `assignments` | Returns active and suspended assignments. Deletion ends a segment at the effective date. A segment ends at its next transition or the coverage bound, whichever comes first. |

| Official family | Suggested identity and assignments |
| --- | --- |
| 36723 procedure lists and tariffs | Procedure classification, subprocedure or billing code as level. Relative-value points, coverage category and billing annotations as assignments. |
| 28658 materials | Material classification or product as level. Coverage category, ceiling in KRW, billing unit and product identifiers as assignments. |
| 26307 drug list and 36163 herbal preparations | Feed-specific product schemes and original product codes. Ceiling in KRW, packaging and listing category as assignments. |
| 38049 conversion factor | Institution type as code and service year in scope. Exact KRW per point as the value. |
| Copayment tables | Separate statutory and administrative-rule feeds for 002813 Schedule 2, 43592, 36368, 28453, 65226 and relevant provisions in 006697. Use the original item, special code, or clause/row identifier and the setting and affected population in scope. Assign percent, fixed KRW, and rule conditions with separate evidence. |

Baseline rows establish assignments and may establish an initial suspension. `new` introduces an absent key, `change` patches an existing key, `delete` ends it, `suspension` suspends an active key, and `resume` reactivates a suspended key. A `correction` identifies an event in an earlier delta edition and replaces its operation and patch for the same key and effective date. The source input retains both records and the folded segment references the correction. Replay uses all supplied corrections and answers by date of service.

### Clipped October view

Supply these two ledger fields with the September 1 full baseline and the October delta. Replay uses both editions to derive state. Queries and returned segments are bounded to October 1 through October 31. If `covered_from` is omitted or null, the same editions expose September 1 onward.

```json
{
  "covered_from": "20201001",
  "covered_until": "20201101"
}
```

`replay_introduction` defaults to `false`. Set it to `true` when a code enters the verified replay at the event date. Optional `first_listing` defaults to null and has `date` and `evidence` fields and an optional `until`, the effective date of the first notice after the listing whose attachments are missing from the cache; the listing proves nothing on or after that date. The listing date must be on or before the event date and the evidence must resolve to an attachment. The earlier listing date preserves provenance without opening an operative segment. Before a replay introduction, status is `해당일 확인 불가` unless the first listing and the effective event date coincide, in which case status is `시행 전` for dates inside the verified window.

In the HIRA 항암요법 notice ledger a `new` event's `patch` can also carry these fields. `row_serial` and `row_disease` record the serial and 대상질환 of the notice row the evidence points to, and `row_section` the disease section of the key; the locator check compares them and the regimen cell with the cited row. The section is compared unless the 대상질환 cell already matched or the cited rows are all 신설 rows, whose section the notice reader takes from the preceding heading. In this ledger a `first_listing` date must equal the single effective date in the cited notice's addendum, and every L1 삭제 row up to the evaluation date must appear as a `delete` event; the loader fails otherwise. `wording` with value `restated` marks an event whose notice only reprints the regimen text that an earlier notice already set, so the earlier notice stays the wording source and this one counts as corroboration. Its `evidence` is the old-side row with the same text. `deleted_by` on a placeholder `new` event that is followed by a same-date `delete` names the notice number that deleted the row, when the deletion is known only from a later notice's explanation.

`uncertainty` defaults to null. If conflicting values lack a proved effective date, use `value: null` with an `uncertainty` object containing `kind: conflicting_values_unknown_effective_date`, `evaluation_from`, `prior` and `conflicting`. The final two fields hold distinct locators, and the assignment’s `evidence` is the `conflicting` locator. This records an unresolved as-of value. A standalone null value is an explicit clear.

The ledger rejects duplicate edition and event IDs, duplicate effective operations, unresolved attachment references, missing or already superseded correction targets, invalid transitions, gaps in edition sequence, reversed edition issue dates, and decreasing effective dates within an edition. Multi-event transitions for one key on the same date require distinct positive order values. Later-issued editions can contain dates earlier than deferred row dates in an earlier edition. The effective-date fold applies those transitions in date order. Queries outside the verified window raise an error. Use a fresh checked full edition to restart after a gap.

## Replay command output

Stdout now contains only `{"count": N}` on a successful replay, including when callers pass `--count` or specify `--private-output`. Consumers of the former detailed stdout JSON should pass `--private-output` and read the generated file. It contains the count, schema version, feed ID, as-of date, edition metadata and segments. The path must resolve within one of the checked, Git-ignored and untracked material audit directories. `--state` requires `--code` and `--private-output` and writes the state JSON to that path with empty stdout. `--count` and `--private-output` are mutually exclusive.
