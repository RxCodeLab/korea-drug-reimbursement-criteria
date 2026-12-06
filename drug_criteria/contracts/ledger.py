from collections import defaultdict
from dataclasses import dataclass, replace
import re
from urllib.parse import urlsplit

from drug_criteria.contracts.coverage_dates import parse_date


SCHEMA_VERSION = 1
DELTA_OPERATIONS = frozenset({"new", "change", "delete", "suspension", "resume"})
PATCH_OPERATIONS = frozenset({"baseline", "new", "change", "resume"})
DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
SHA256 = re.compile(r"[a-f0-9]{64}")


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a nonempty string")


def _digest(value):
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise ValueError("Expected a lowercase SHA-256 digest")


def _positive(value):
    if type(value) is not int or value < 1:
        raise ValueError("Expected a positive integer")


@dataclass(frozen=True, order=True)
class Identity:
    regime: str
    issuer: str
    scheme: str
    level: str
    value: str
    scope: str

    def __post_init__(self):
        for value in (self.regime, self.issuer, self.scheme, self.level, self.value, self.scope):
            _text(value)


@dataclass(frozen=True)
class CodeKey:
    identity: Identity
    valid_from: str
    valid_to: str

    def __post_init__(self):
        parse_date(self.valid_from)
        parse_date(self.valid_to)
        if self.valid_from >= self.valid_to:
            raise ValueError("Empty or reversed code interval")


@dataclass(frozen=True)
class Attachment:
    ordinal: int
    sha256: str

    def __post_init__(self):
        _positive(self.ordinal)
        _digest(self.sha256)


@dataclass(frozen=True)
class Locator:
    edition_id: str
    attachment: int
    sha256: str
    table: str
    row: int
    sheet: str | None = None
    column: int | None = None
    member: str | None = None
    member_sha256: str | None = None
    page: int | None = None

    def __post_init__(self):
        _text(self.edition_id)
        _positive(self.attachment)
        _digest(self.sha256)
        _text(self.table)
        _positive(self.row)
        if self.sheet is not None:
            _text(self.sheet)
        if self.column is not None:
            _positive(self.column)
        if self.page is not None:
            _positive(self.page)
        if self.member is not None:
            _text(self.member)
            _digest(self.member_sha256)
        elif self.member_sha256 is not None:
            raise ValueError("Member hash requires a member path")


@dataclass(frozen=True)
class Assignment:
    name: str
    value: str | None
    evidence: Locator
    unit: str | None = None

    def __post_init__(self):
        _text(self.name)
        if self.value is not None and not isinstance(self.value, str):
            raise ValueError("Assignment values must be strings or null")
        if self.unit is not None:
            _text(self.unit)
            if self.value is None or not DECIMAL.fullmatch(self.value):
                raise ValueError("A quantity requires an exact decimal string")


@dataclass(frozen=True)
class Event:
    id: str
    key: Identity
    operation: str
    evidence: Locator
    patch: tuple[Assignment, ...] = ()
    effective_date: str | None = None
    effective_evidence: Locator | None = None
    order: int | None = None
    corrects: str | None = None
    replacement: str | None = None
    baseline_suspended: bool = False

    def __post_init__(self):
        _text(self.id)
        if self.effective_date is not None:
            parse_date(self.effective_date)
            if self.effective_evidence is None:
                raise ValueError("A row date requires its evidence")
        elif self.effective_evidence is not None:
            raise ValueError("Effective-date evidence requires a row date")
        if type(self.baseline_suspended) is not bool or (self.baseline_suspended and self.operation != "baseline"):
            raise ValueError("Initial suspension requires a baseline event")
        if self.order is not None:
            _positive(self.order)
        if self.operation == "correction":
            _text(self.corrects)
            if self.replacement not in DELTA_OPERATIONS or self.order is not None:
                raise ValueError("Correction requires a replacement delta operation")
        elif self.operation not in DELTA_OPERATIONS | {"baseline"}:
            raise ValueError("Unknown ledger operation")
        elif self.corrects is not None or self.replacement is not None:
            raise ValueError("Correction metadata requires a correction event")
        operation = self.replacement if self.operation == "correction" else self.operation
        names = {field.name for field in self.patch}
        if len(names) != len(self.patch):
            raise ValueError("Duplicate field in event patch")
        if self.patch and operation not in PATCH_OPERATIONS:
            raise ValueError("Operation does not accept a patch")
        if not self.patch and operation in {"baseline", "new", "change"}:
            raise ValueError("Operation requires a patch")


@dataclass(frozen=True)
class Edition:
    id: str
    notice: str
    publisher: str
    url: str
    issued_date: str
    effective_date: str
    kind: str
    attachments: tuple[Attachment, ...]
    events: tuple[Event, ...]
    sequence: int
    parser_version: str
    input_sha256: str

    def __post_init__(self):
        for value in (self.id, self.notice, self.publisher, self.parser_version, self.url):
            _text(value)
        parsed = urlsplit(self.url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError("Expected a public HTTPS source URL")
        parse_date(self.issued_date)
        parse_date(self.effective_date)
        _positive(self.sequence)
        _digest(self.input_sha256)
        if self.kind not in {"full", "delta"}:
            raise ValueError("Unknown edition kind")
        if not self.attachments or len({item.ordinal for item in self.attachments}) != len(self.attachments):
            raise ValueError("Edition requires unique attachment ordinals")


@dataclass(frozen=True)
class Segment:
    key: CodeKey
    event_id: str
    status: str
    evidence: Locator
    assignments: tuple[Assignment, ...]
    effective_evidence: Locator | None


def _resolved_events(editions):
    events = {}
    replacements = {}
    event_ids = set()
    for edition in editions:
        attachments = {item.ordinal: item.sha256 for item in edition.attachments}
        operations = set()
        previous_date = edition.effective_date if edition.kind == "full" else ""
        for event in edition.events:
            if event.id in event_ids:
                raise ValueError(f"Duplicate event ID: {event.id}")
            event_ids.add(event.id)
            locators = [event.evidence, *(field.evidence for field in event.patch)]
            if event.effective_evidence is not None:
                locators.append(event.effective_evidence)
            for locator in locators:
                if locator.edition_id != edition.id or attachments.get(locator.attachment) != locator.sha256:
                    raise ValueError(f"Unresolved event evidence: {event.id}")
            effective = event.effective_date or edition.effective_date
            if (edition.kind == "full") != (event.operation == "baseline"):
                raise ValueError(f"Event incompatible with edition kind: {event.id}")
            if edition.kind == "full" and effective != edition.effective_date:
                raise ValueError(f"Baseline event date differs from edition date: {event.id}")
            if effective < previous_date:
                raise ValueError(f"Out-of-order event in edition: {event.id}")
            previous_date = effective
            patch = tuple(sorted((field.name, field.value, field.unit) for field in event.patch))
            operation = (event.key, effective, event.operation, event.corrects, patch)
            if operation in operations:
                raise ValueError(f"Duplicate event operation: {event.id}")
            operations.add(operation)
            if event.operation == "correction":
                target = events.get(event.corrects)
                if target is None or event.corrects in replacements:
                    raise ValueError(f"Missing or already corrected event: {event.id}")
                target_event, target_date, target_edition = target
                if target_edition == edition.id or target_event.operation == "baseline":
                    raise ValueError(f"Correction requires an earlier delta edition: {event.id}")
                if event.key != target_event.key or effective != target_date:
                    raise ValueError(f"Correction must match target key and effective date: {event.id}")
                replacements[event.corrects] = replace(
                    event, operation=event.replacement, order=target_event.order, corrects=None, replacement=None,
                )
            else:
                events[event.id] = (event, effective, edition.id)
    return (
        (replacements.get(event.id, event), effective)
        for event, effective, _ in events.values()
    )


@dataclass(frozen=True)
class Ledger:
    feed_id: str
    regime: str
    scheme: str
    scope: str
    covered_until: str
    editions: tuple[Edition, ...]

    def __post_init__(self):
        for value in (self.feed_id, self.regime, self.scheme, self.scope):
            _text(value)
        parse_date(self.covered_until)
        if not self.editions or self.editions[0].kind != "full":
            raise ValueError("Ledger requires a full baseline")
        if self.covered_until <= self.editions[0].effective_date:
            raise ValueError("Ledger coverage must extend beyond its baseline")
        ids = set()
        previous_issue = ""
        for sequence, edition in enumerate(self.editions, 1):
            if edition.sequence != sequence or edition.issued_date < previous_issue:
                raise ValueError(f"Out-of-order or missing edition: {edition.id}")
            if edition.id in ids or (sequence > 1 and edition.kind != "delta"):
                raise ValueError(f"Duplicate edition or additional baseline: {edition.id}")
            ids.add(edition.id)
            previous_issue = edition.issued_date

    def replay(self, as_of: str) -> tuple[Segment, ...]:
        parse_date(as_of)
        baseline = self.editions[0].effective_date
        if not baseline <= as_of < self.covered_until:
            raise ValueError("Date outside verified ledger coverage")
        transitions = defaultdict(list)
        for event, effective in _resolved_events(self.editions):
            if effective < baseline or (effective == baseline and event.operation != "baseline"):
                raise ValueError(f"Delta must follow the baseline: {event.id}")
            if (event.key.regime, event.key.scheme) != (self.regime, self.scheme):
                raise ValueError(f"Event outside ledger regime or scheme: {event.id}")
            transitions[event.key].append((effective, event.order or 0, event))

        segments = []
        for key, events in sorted(transitions.items()):
            result = _replay_key(key, events, as_of, self.covered_until)
            if result is not None:
                segments.append(result)
        return tuple(segments)


def _replay_key(key, events, as_of, covered_until):
    events.sort(key=lambda item: item[:2])
    status = "absent"
    fields = {}
    previous_date, previous_order = "", 0
    selected = None
    seen = set()
    for effective, order, event in events:
        if effective == previous_date and (not previous_order or order <= previous_order):
            raise ValueError(f"Duplicate or unordered same-day event: {event.id}")
        signature = (effective, event.operation, tuple(sorted((field.name, field.value, field.unit)
                                                             for field in event.patch)))
        if signature in seen:
            raise ValueError(f"Duplicate effective operation: {event.id}")
        seen.add(signature)
        if event.operation in {"baseline", "new"}:
            if status != "absent":
                raise ValueError(f"New assignment already exists: {event.id}")
            status = "suspended" if event.baseline_suspended else "active"
        elif status == "absent":
            raise ValueError(f"Event has no existing assignment: {event.id}")
        elif event.operation == "delete":
            status, fields = "absent", {}
        elif event.operation == "suspension":
            if status != "active":
                raise ValueError(f"Only active assignments can be suspended: {event.id}")
            status = "suspended"
        elif event.operation == "resume":
            if status != "suspended":
                raise ValueError(f"Only suspended assignments can resume: {event.id}")
            status = "active"
        fields.update((field.name, field) for field in event.patch)
        if effective <= as_of:
            selected = (effective, event, status, tuple(fields[name] for name in sorted(fields)))
        elif previous_date <= as_of:
            covered_until = min(covered_until, effective)
        previous_date, previous_order = effective, order

    if selected is None or selected[2] == "absent":
        return None
    start, event, status, assignments = selected
    return Segment(CodeKey(key, start, covered_until), event.id, status, event.evidence,
                   assignments, event.effective_evidence)


def _locator(data):
    return Locator(**data)


def _assignment(*, evidence, **data):
    return Assignment(evidence=_locator(evidence), **data)


def _event(*, key, evidence, patch=(), effective_evidence=None, **data):
    return Event(key=Identity(**key), evidence=_locator(evidence),
                 effective_evidence=_locator(effective_evidence) if effective_evidence is not None else None,
                 patch=tuple(_assignment(**field) for field in patch), **data)


def _edition(*, attachments, events, **data):
    return Edition(attachments=tuple(Attachment(**item) for item in attachments),
                   events=tuple(_event(**event) for event in events), **data)


def ledger_from_json(*, schema_version, editions, **data):
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        raise ValueError("Unsupported ledger schema version")
    return Ledger(editions=tuple(_edition(**edition) for edition in editions), **data)
